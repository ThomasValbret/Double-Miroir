"""Conversational vertical slice — single ReAct harness wired to the gateway."""

from double_miroir.app.conversation.inference import ChatInferenceConfig, InferenceParams
from double_miroir.app.conversation.service import ConversationService

__all__ = ["ChatInferenceConfig", "ConversationService", "InferenceParams"]
