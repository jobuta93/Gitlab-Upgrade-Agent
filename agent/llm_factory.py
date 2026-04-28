"""
LLM factory — returns a LangChain chat model for either OpenAI or Ollama.

Usage:
    llm = create_llm()                          # reads LLM_PROVIDER from env
    llm = create_llm(provider="openai")
    llm = create_llm(provider="ollama", model="llama3.1:70b")
"""
from __future__ import annotations

import os
import logging
from typing import Optional

from langchain_core.language_models import BaseChatModel

logger = logging.getLogger(__name__)


def create_llm(
    provider: Optional[str] = None,
    model: Optional[str] = None,
    temperature: float = 0,
) -> BaseChatModel:
    """
    Factory that returns the configured chat model.

    Priority for provider/model:
      1. Explicit argument
      2. Environment variable (LLM_PROVIDER, OPENAI_MODEL, OLLAMA_MODEL)
      3. Defaults (openai / gpt-4o)
    """
    provider = provider or os.getenv("LLM_PROVIDER", "openai").lower()

    if provider == "openai":
        return _build_openai(model, temperature)
    elif provider == "ollama":
        return _build_ollama(model, temperature)
    else:
        raise ValueError(
            f"Unknown LLM_PROVIDER '{provider}'. "
            "Supported values: 'openai', 'ollama'"
        )


def _build_openai(model: Optional[str], temperature: float) -> BaseChatModel:
    try:
        from langchain_openai import ChatOpenAI
    except ImportError:
        raise ImportError("Run: pip install langchain-openai")

    resolved_model = model or os.getenv("OPENAI_MODEL", "gpt-4o")
    api_key = os.getenv("OPENAI_API_KEY")

    if not api_key:
        raise EnvironmentError(
            "OPENAI_API_KEY is not set. Add it to your .env file."
        )

    logger.info(f"[LLM] Using OpenAI — model: {resolved_model}")
    return ChatOpenAI(
        model=resolved_model,
        temperature=temperature,
        api_key=api_key,
    )


def _build_ollama(model: Optional[str], temperature: float) -> BaseChatModel:
    try:
        from langchain_ollama import ChatOllama
    except ImportError:
        raise ImportError("Run: pip install langchain-ollama")

    resolved_model = model or os.getenv("OLLAMA_MODEL", "llama3.1:8b")
    base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")

    logger.info(f"[LLM] Using Ollama — model: {resolved_model} @ {base_url}")
    return ChatOllama(
        model=resolved_model,
        temperature=temperature,
        base_url=base_url,
    )
