"""Send traces of each question to Langfuse with OpenTelemetry.

Tracing is optional. start_tracing() turns it on only when LANGFUSE_PUBLIC_KEY,
LANGFUSE_SECRET_KEY and LANGFUSE_HOST are set (langfuse/create_env.py adds
them to .env). Without them nothing is sent, and get_tracer() returns
OpenTelemetry's built-in "do nothing" tracer, so agent.py can always open
spans without checking whether tracing is on.

What ends up in Langfuse for one question:
    chat.question                 (agent.py: question and answer)
      anthropic.messages.create   (from the anthropic SDK: model, tokens, timing)
      tool.search_products        (agent.py: tool input, result, error flag)
      anthropic.messages.create
      ...

Never put the web session ID in a span: it works like a password. A chat is
grouped in Langfuse by a separate random conversation ID instead.
"""
import atexit
import base64
import os
import secrets

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

SERVICE_NAME = "shop-agent"
# Langfuse's OpenTelemetry endpoint, added to LANGFUSE_HOST.
OTEL_TRACES_PATH = "/api/public/otel/v1/traces"
# Langfuse v4 ingestion: each span is stored as its own observation.
INGESTION_VERSION = "4"
# Long tool results are cut to this many characters, so one span stays small.
MAX_ATTRIBUTE_CHARS = 4000

# Set by start_tracing(). Tests set it to a provider that keeps spans in memory.
TRACER_PROVIDER = None
# Whether spans may hold the question, answer and tool results.
# Set LANGFUSE_TRACE_CONTENT=false in .env to send only timings, names and counts.
RECORD_CONTENT = True


# Attributes every span needs so Langfuse v4 can filter on it. Langfuse
# filters each span on its own, not the whole trace.
# The scenario attributes are set only when a planned test scenario is run
# (scenarios/), so its traces can be found by scenario ID.
INHERITED_ATTRIBUTES = [
    "langfuse.trace.name",
    "langfuse.session.id",
    "shopping.scenario_id",
    "langfuse.trace.metadata.scenario_id",
]


class CopyLangfuseAttributes(SpanProcessor):
    """Copy INHERITED_ATTRIBUTES from a span's parent onto the new span.

    Our own spans set these attributes themselves, but the anthropic SDK's
    spans (one per Claude call) can't be given extra attributes. Without
    this they show an empty "Trace Name" in Langfuse and disappear when
    the table is filtered by trace name.

    A class is needed here because OpenTelemetry only accepts span
    processors as SpanProcessor subclasses. It holds no state.
    """

    def on_start(self, span, parent_context=None):
        parent = trace.get_current_span(parent_context)
        # A parent from another process, or none at all, has no readable attributes.
        parent_attributes = getattr(parent, "attributes", None)
        if not parent_attributes:
            return
        for name in INHERITED_ATTRIBUTES:
            if name in parent_attributes and name not in span.attributes:
                span.set_attribute(name, parent_attributes[name])


def make_provider(span_processor):
    """A tracer provider that sends spans to span_processor after copying
    the Langfuse attributes down to child spans. Tests pass an in-memory one."""
    provider = TracerProvider(resource=Resource.create({"service.name": SERVICE_NAME}))
    # Processors run in the order they are added, so the copy happens first.
    provider.add_span_processor(CopyLangfuseAttributes())
    provider.add_span_processor(span_processor)
    return provider


def langfuse_settings():
    """Return the Langfuse settings from the environment, or None if any is missing."""
    public_key = os.environ.get("LANGFUSE_PUBLIC_KEY", "")
    secret_key = os.environ.get("LANGFUSE_SECRET_KEY", "")
    host = os.environ.get("LANGFUSE_HOST", "")
    if public_key == "" or secret_key == "" or host == "":
        return None
    return {"public_key": public_key, "secret_key": secret_key, "host": host.rstrip("/")}


def build_exporter(settings):
    """Make the exporter that posts spans to Langfuse over OTLP/HTTP."""
    # Langfuse uses HTTP Basic auth: base64 of "public_key:secret_key".
    pair = settings["public_key"] + ":" + settings["secret_key"]
    token = base64.b64encode(pair.encode("utf-8")).decode("ascii")
    headers = {
        "Authorization": "Basic " + token,
        "x-langfuse-ingestion-version": INGESTION_VERSION,
    }
    return OTLPSpanExporter(endpoint=settings["host"] + OTEL_TRACES_PATH, headers=headers)


def start_tracing():
    """Turn tracing on if Langfuse is configured. Returns True if it is on.

    Call it after .env is loaded and before the anthropic client is created,
    because the SDK looks for the tracer provider when it makes its spans.
    """
    global TRACER_PROVIDER, RECORD_CONTENT

    if TRACER_PROVIDER is not None:
        return True     # already started (e.g. create_client() called twice)

    settings = langfuse_settings()
    if settings is None:
        return False

    RECORD_CONTENT = os.environ.get("LANGFUSE_TRACE_CONTENT", "true").lower() != "false"

    # The batch processor sends spans from a background thread, so tracing
    # never makes an answer slower; spans arrive in Langfuse a few seconds later.
    provider = make_provider(BatchSpanProcessor(build_exporter(settings)))
    trace.set_tracer_provider(provider)
    TRACER_PROVIDER = provider

    # Send any spans still waiting in the batch when the program exits.
    atexit.register(stop_tracing)
    return True


def stop_tracing():
    """Send the remaining spans and turn tracing off."""
    global TRACER_PROVIDER
    if TRACER_PROVIDER is None:
        return
    TRACER_PROVIDER.shutdown()
    TRACER_PROVIDER = None


def is_enabled():
    return TRACER_PROVIDER is not None


def get_tracer():
    if TRACER_PROVIDER is not None:
        return TRACER_PROVIDER.get_tracer(SERVICE_NAME)
    # No provider: OpenTelemetry hands back a tracer whose spans do nothing.
    return trace.get_tracer(SERVICE_NAME)


def anthropic_client_options():
    """The open_telemetry option for anthropic.Anthropic(), or None to use the defaults."""
    if TRACER_PROVIDER is None:
        return None
    content_mode = "metadata_only"
    if RECORD_CONTENT:
        content_mode = "content"
    return {"tracer_provider": TRACER_PROVIDER, "traces": {"content_mode": content_mode}}


def new_conversation_id():
    """A random ID that groups one chat's traces into a Langfuse session."""
    return "conv-" + secrets.token_hex(8)


def shorten(text):
    if len(text) <= MAX_ATTRIBUTE_CHARS:
        return text
    return text[:MAX_ATTRIBUTE_CHARS] + "... (cut)"


def set_common_attributes(span, conversation_id, scenario_id=None):
    """Attributes Langfuse needs on every span (v4 filters on each span, not the trace)."""
    span.set_attribute("langfuse.trace.name", "chat.question")
    if conversation_id:
        span.set_attribute("langfuse.session.id", conversation_id)
    if scenario_id:
        # shopping.scenario_id links the trace to its scenario plan. The
        # metadata copy shows up in Langfuse's metadata column and filters.
        span.set_attribute("shopping.scenario_id", scenario_id)
        span.set_attribute("langfuse.trace.metadata.scenario_id", scenario_id)


def set_content(span, name, value):
    """Set an input/output attribute, but only when content recording is on."""
    if RECORD_CONTENT:
        span.set_attribute(name, shorten(value))
