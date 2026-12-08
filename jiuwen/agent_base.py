"""The parts of OSWorld's jiuwen/openjiuwen_agent.py the WAA agent uses, copied verbatim.

openjiuwen_agent.py itself is the OSWorld agent (desktop_env, skills, the gate); this
keeps only the model setup, the base cua prompt and the shared constants.
"""
from __future__ import annotations

import os

from dotenv import load_dotenv

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(REPO_ROOT, ".env"))

from openjiuwen.core.foundation.llm import Model, ModelClientConfig, ModelRequestConfig  # noqa: E402
from openjiuwen.harness.subagents.cua_agent import _default_system_prompt  # noqa: E402
from openjiuwen.harness.tools.cua.cua_capabilities import (APP_LIFECYCLE_CUA_TOOL_NAMES,  # noqa: E402
                                                           CORE_CUA_TOOL_NAMES, INPUT_CUA_TOOL_NAMES)

EXIT_AGENT_ERROR = 3  # agent returned result_type=error (e.g. max iterations); run_task.py reads it

# Where a [181001] model call failure re-routes to. Same env var and default as
# jiuwen-terminal-bench's refusal fallback, so the two harnesses stay in step.
FALLBACK_MODEL = (os.environ.get("OPENJIUWEN_REFUSAL_FALLBACK_MODEL")
                  or "anthropic/claude-opus-4.8").strip()
# OpenRouter serves this model from ~10 endpoints and picked "Claude Platform on
# AWS" for every one of our runs; its output content filter is what 403'd task
# 014 (see model_fallback_rail). Prefer Anthropic's own endpoint, but still
# allow the others rather than failing the run when it is unavailable.
PROVIDER_PREFERENCE = {"order": ["anthropic"], "allow_fallbacks": True}
# OpenRouter's `reasoning.effort` (none | minimal | low | medium | high | xhigh | max).
# Unset sends no reasoning parameter at all, which on Claude Sonnet 5 means
# Anthropic's own default: adaptive thinking at effort "high". Note OpenRouter's
# `reasoning: {"enabled": true}` without an effort would drop to "medium".
REASONING_EFFORT = os.environ.get("REASONING_EFFORT", "").strip().strip('"')

CUA_CAPABILITIES = ["core", "input", "app_lifecycle"]  # every cua tool but kill_app
CUA_TOOL_NAMES = CORE_CUA_TOOL_NAMES + INPUT_CUA_TOOL_NAMES + APP_LIFECYCLE_CUA_TOOL_NAMES


BASE_BROWSER_HANDOFF = (
    "Browser tasks are not yours: web page automation belongs to the browser agent — report back instead of "
    "driving a browser through desktop input. This means an actual web browser such as Chrome, Edge, or Firefox. "
    "Electron desktop applications — Discord, Slack, VS Code, Spotify and the like — are ordinary native "
    "application windows even though Chromium renders them, and driving them IS your job; do not hand them to "
    "the browser agent, which cannot reach them. "
)


def _swap(text: str, swaps) -> str:
    for old, new in swaps:
        if old not in text:
            raise ValueError(f"prompt sentence to swap not found: {old[:60]!r}...")
        text = text.replace(old, new)
    return text


def base_prompt(browser_agent: bool = False) -> str:
    prompt = _default_system_prompt("en", CUA_TOOL_NAMES)
    return prompt if browser_agent else _swap(prompt, [(BASE_BROWSER_HANDOFF, "")])


def build_model(model_name: str = "") -> Model:
    client = ModelClientConfig(client_provider="OpenRouter", api_key=os.environ["OPENROUTER_API_KEY"],
                               api_base=os.environ["OPENROUTER_API_BASE"])
    name = (model_name or os.environ["MODEL_NAME"]).strip().strip('"')
    # Extra ModelRequestConfig fields are forwarded to the OpenAI SDK as keyword
    # arguments, which rejects an unknown `provider=`; `extra_body` is the one it
    # accepts, and it puts the contents in the request body for OpenRouter.
    extra_body = {"provider": PROVIDER_PREFERENCE}
    if REASONING_EFFORT:
        extra_body["reasoning"] = {"effort": REASONING_EFFORT}
    return Model(model_client_config=client,
                 model_config=ModelRequestConfig(model=name, extra_body=extra_body))
