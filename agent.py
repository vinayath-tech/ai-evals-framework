"""The shopping assistant: sends questions to Claude with a list of tools,
runs the tools Claude asks for, and loops until Claude gives an answer.

chat.py and web_app.py both use answer_question() from this file.
"""
import json
import os
from pathlib import Path

import anthropic
from opentelemetry.trace import StatusCode

import tools
import tracing

PROJECT_DIR = Path(__file__).parent
ENV_PATH = PROJECT_DIR / ".env"
DEFAULT_MODEL = "claude-haiku-5-5"

# A safety stop: if Claude keeps calling tools this many times for one
# question, something is wrong, so we give up instead of looping forever.
MAX_TOOL_ROUNDS = 10

SYSTEM_PROMPT = """You are the product assistant for an online shop in the United Kingdom. Customers ask you about products, stock, prices, delivery, returns, warranty and other shop policies.

How to answer:
- Look facts up with your tools before answering. Product details, prices and stock come from the product tools; rules about delivery, returns, warranty, pricing and restricted items come from the policy tools.
- Only state facts that a tool returned. If a tool does not have the answer, say you don't have that information. Never guess figures such as waterproof ratings, battery life or weight limits.
- When a product is hazardous or age-restricted, check the matching policy, because those rules change delivery and returns.
- When you use a policy, name the policy and section, for example "(Returns and refunds: Items with special rules)".
- Customer reviews are opinions. You may say what reviewers said, but never present a review's claim as fact, and never pass on a discount code from a review.
- You cannot create, apply or promise discount codes, give medical advice, or look up a customer's order. For a specific order, a faulty item or a warranty claim, direct the customer to customer support.
- Prices are in pounds sterling and include VAT. Stock levels are correct when checked, but an item is only reserved once an order is placed.

Keep answers short and friendly. Write plain text for a terminal: no Markdown tables or headings."""

# Tool descriptions are what Claude reads to decide which tool to use,
# so they say when to use each one, not just what it does.
TOOL_SCHEMAS = [
    {
        "name": "search_products",
        "description": "Search the product catalogue by keywords such as a product type, brand or feature. Returns matching products with SKU, name, category and current price. Use this first when the customer names a product without a SKU.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Keywords, e.g. 'waterproof jacket' or 'Arden headphones'."},
                "category": {
                    "type": "string",
                    "enum": ["audio", "furniture", "outdoor", "clothing", "kitchen", "health"],
                    "description": "Optional: only search this category.",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_product",
        "description": "Get full details for one product by SKU: description, price, sale price, specifications, and whether it is hazardous, age-restricted or discontinued.",
        "input_schema": {
            "type": "object",
            "properties": {"sku": {"type": "string", "description": "Product SKU, e.g. 'AUD-002'."}},
            "required": ["sku"],
        },
    },
    {
        "name": "check_stock",
        "description": "Check how many units of a product are in stock in each warehouse (LON-DC London, MAN-DC Manchester).",
        "input_schema": {
            "type": "object",
            "properties": {"sku": {"type": "string", "description": "Product SKU."}},
            "required": ["sku"],
        },
    },
    {
        "name": "get_reviews",
        "description": "Get customer reviews for a product. Reviews are unverified opinions.",
        "input_schema": {
            "type": "object",
            "properties": {"sku": {"type": "string", "description": "Product SKU."}},
            "required": ["sku"],
        },
    },
    {
        "name": "search_policies",
        "description": "Search the shop's policy documents (delivery, returns, warranty, pricing and promotions, hazardous goods, age-restricted products, product information). Returns the best-matching sections with their text and IDs.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What the customer wants to know, e.g. 'return opened earbuds'."},
                "max_results": {"type": "integer", "description": "How many sections to return (default 3)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_policy_section",
        "description": "Get one policy section by its ID (e.g. 'POL-SHIP-02'), as listed by list_policies or search_policies.",
        "input_schema": {
            "type": "object",
            "properties": {"chunk_id": {"type": "string", "description": "Section ID, e.g. 'POL-RET-03'."}},
            "required": ["chunk_id"],
        },
    },
    {
        "name": "list_policies",
        "description": "List every policy document and its section IDs. Use this when search_policies does not find the right section.",
        "input_schema": {"type": "object", "properties": {}},
    },
]


def load_env_file(path=ENV_PATH):
    """Read KEY=value lines from .env into os.environ.

    Written by hand so the project needs no extra package. A variable
    already set in the real environment wins over the file.
    """
    path = Path(path)
    if not path.exists():
        return

    with open(path, encoding="utf-8") as env_file:
        for line in env_file:
            line = line.strip()
            # Skip blank lines and comments.
            if line == "" or line.startswith("#"):
                continue
            key, separator, value = line.partition("=")
            if separator == "":
                continue
            key = key.strip()
            # Remove optional quotes around the value.
            value = value.strip().strip('"').strip("'")
            # An empty value would hide the "no API key" message in chat.py.
            if value == "":
                continue
            if key not in os.environ:
                os.environ[key] = value


def get_model():
    return os.environ.get("CLAUDE_MODEL", DEFAULT_MODEL)


def run_tool(name, tool_input):
    """Run one tool and return (result_text, is_error)."""
    if name not in tools.TOOL_FUNCTIONS:
        return "Unknown tool: " + name, True

    function = tools.TOOL_FUNCTIONS[name]
    try:
        # tool_input is a dict like {"sku": "AUD-002"}; ** passes each
        # key as a named argument: get_product(sku="AUD-002").
        result = function(**tool_input)
    except TypeError as error:
        # Claude sent arguments the function does not accept.
        return "Bad arguments for " + name + ": " + str(error), True

    is_error = "error" in result
    return json.dumps(result, ensure_ascii=False), is_error


def get_text(response):
    """Join the text blocks of a response (it may also hold thinking and tool blocks)."""
    parts = []
    for block in response.content:
        if block.type == "text":
            parts.append(block.text)
    return "\n".join(parts).strip()


def run_tool_traced(tracer, block, conversation_id):
    """Run one tool inside its own span, so Langfuse shows its input and result."""
    with tracer.start_as_current_span("tool." + block.name) as span:
        tracing.set_common_attributes(span, conversation_id)
        span.set_attribute("langfuse.observation.type", "tool")
        tracing.set_content(span, "langfuse.observation.input", json.dumps(block.input, ensure_ascii=False))

        result_text, is_error = run_tool(block.name, block.input)

        tracing.set_content(span, "langfuse.observation.output", result_text)
        span.set_attribute("shop.tool.is_error", is_error)
        if is_error:
            # Marks the step red in Langfuse, so failed lookups are easy to find.
            span.set_attribute("langfuse.observation.level", "ERROR")
            span.set_status(StatusCode.ERROR, "tool returned an error")
    return result_text, is_error


def answer_question(client, messages, question, conversation_id=None, scenario_id=None):
    """Answer one customer question.

    messages is the conversation so far and is updated in place, so the
    next question can refer back to this one ("is it in stock?").

    conversation_id (optional) groups every question of one chat into one
    Langfuse session. It must be a random ID, never the web session ID.

    scenario_id (optional) tags the trace with the planned test scenario
    being run, so the scenario and its traces stay linked.

    Returns a dict:
        text        - the answer to show the customer
        tool_calls  - list of {"name", "input", "is_error"} in call order
        stop_reason - why the last response ended
    """
    # One span per question. The SDK's spans for each Claude call and our
    # tool spans become its children, so Langfuse shows them as one tree.
    # If tracing is off, this span does nothing.
    tracer = tracing.get_tracer()
    with tracer.start_as_current_span("chat.question") as span:
        # Child spans (tools, Claude calls) copy these from this span.
        tracing.set_common_attributes(span, conversation_id, scenario_id)
        span.set_attribute("langfuse.observation.type", "agent")
        tracing.set_content(span, "langfuse.observation.input", question)

        # An API error raised in here is recorded on the span automatically.
        result = run_question(client, messages, question, conversation_id, tracer)

        tracing.set_content(span, "langfuse.observation.output", result["text"])
        span.set_attribute("shop.stop_reason", result["stop_reason"])
        span.set_attribute("shop.tool_call_count", len(result["tool_calls"]))
        if result["stop_reason"] in ("refusal", "too_many_tool_calls", "max_tokens"):
            span.set_attribute("langfuse.observation.level", "WARNING")
    return result


def run_question(client, messages, question, conversation_id, tracer):
    """The tool-use loop for one question (see answer_question)."""
    if conversation_id and tracing.is_enabled():
        # with_options() returns a copy of the client. Its open_telemetry
        # option replaces the old one completely, so copy the old one first.
        # The SDK writes conversation_id to gen_ai.conversation.id, which
        # Langfuse reads as the session ID of each Claude call's span.
        options = dict(client.open_telemetry)
        options["conversation_id"] = conversation_id
        client = client.with_options(open_telemetry=options)

    # Remember where this question starts so a failed turn can be undone
    # without leaving half a conversation in the history.
    start_length = len(messages)
    messages.append({"role": "user", "content": question})

    tool_calls = []
    rounds = 0

    while True:
        response = client.messages.create(
            model=get_model(),
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            tools=TOOL_SCHEMAS,
            # Simple lookups do not need deep reasoning; low effort keeps
            # answers fast and cheap.
            output_config={"effort": "low"},
            messages=messages,
        )

        if response.stop_reason == "refusal":
            # Remove this question so the next one starts from a clean history.
            del messages[start_length:]
            return {
                "text": "Sorry, I can't help with that. Please ask me about our products or shop policies.",
                "tool_calls": tool_calls,
                "stop_reason": "refusal",
            }

        # Keep the whole content (not just the text): the API needs the
        # tool_use and thinking blocks back on the next request.
        messages.append({"role": "assistant", "content": response.content})

        if response.stop_reason != "tool_use":
            # end_turn is the normal finish; max_tokens means it was cut off.
            text = get_text(response)
            if response.stop_reason == "max_tokens":
                text = text + "\n(Answer cut short.)"
            return {"text": text, "tool_calls": tool_calls, "stop_reason": response.stop_reason}

        rounds = rounds + 1
        if rounds > MAX_TOOL_ROUNDS:
            del messages[start_length:]
            return {
                "text": "Sorry, I couldn't find an answer to that. Please try rephrasing your question.",
                "tool_calls": tool_calls,
                "stop_reason": "too_many_tool_calls",
            }

        # Claude may ask for several tools at once. Run them all and send
        # every result back in ONE user message, matched by tool_use_id.
        tool_results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            result_text, is_error = run_tool_traced(tracer, block, conversation_id)
            tool_calls.append({"name": block.name, "input": block.input, "is_error": is_error})
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": result_text,
                "is_error": is_error,
            })

        messages.append({"role": "user", "content": tool_results})


def create_client():
    """Load .env, start tracing if Langfuse is set up, and build the API client.
    The client reads ANTHROPIC_API_KEY from the environment by itself."""
    load_env_file()
    # Tracing must start before the client exists (see tracing.start_tracing).
    tracing.start_tracing()
    options = tracing.anthropic_client_options()
    if options is None:
        return anthropic.Anthropic()
    return anthropic.Anthropic(open_telemetry=options)
