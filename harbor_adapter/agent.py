"""Harbor agent adapter: runs the shop agent once on the case in a task.

Harbor requires agents to be classes that inherit from BaseAgent, so this is
one of the few classes in the project (like web_app.RequestHandler). Its
methods only hand work to the container; the logic is in replay/rollout.py.

Use it with:  harbor run -a harbor_adapter.agent:ShopAgent -m claude-haiku-5-5 ...
"""
import json
import os
import shlex

from harbor.agents.base import BaseAgent

from harbor_adapter.export import provider_key


class ShopAgent(BaseAgent):
    """Run the shop agent once against the case packaged with a Harbor task."""

    # Harbor calls name() on the class, before making an instance.
    @staticmethod
    def name():
        return "shop-agent"

    def version(self):
        return "1.0.0"

    async def setup(self, environment):
        # Everything is installed when the task's Docker image is built.
        return

    async def run(self, instruction, environment, context):
        model = self.model_name or self.extra_env.get("CLAUDE_MODEL")
        if not model:
            raise ValueError("ShopAgent needs a model: pass -m or set CLAUDE_MODEL")

        # Send only the agent provider's key into the container, never the whole
        # host environment (which holds the judge and Langfuse keys too).
        runtime_env = {}
        key = provider_key(model)
        if key and os.environ.get(key):
            runtime_env[key] = os.environ[key]
        for name in self.extra_env:
            runtime_env[name] = self.extra_env[name]

        result = await environment.exec(
            command=("/app/.venv/bin/python -m harbor_adapter.runtime "
                     "--case /app/case.json --output /app/shop-result.json "
                     "--model " + shlex.quote(model)),
            cwd="/app",
            env=runtime_env,
        )
        if result.return_code != 0:
            detail = result.stderr or result.stdout or "no output"
            raise RuntimeError("the shop agent exited with code " + str(result.return_code)
                               + ": " + detail)

        self.logs_dir.mkdir(parents=True, exist_ok=True)
        host_result = self.logs_dir / "shop-result.json"
        await environment.download_file(source_path="/app/shop-result.json",
                                        target_path=host_result)
        evidence = json.loads(host_result.read_text(encoding="utf-8"))
        context.metadata = {"case_id": evidence.get("case_id"), "kind": evidence.get("kind")}
