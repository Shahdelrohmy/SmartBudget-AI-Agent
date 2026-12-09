"""Typed errors. Tools raise these; the graph turns them into escalations."""


class AgentError(Exception):
    code = "AGENT_ERROR"
    user_message = "Something went wrong."

    def __init__(self, message: str | None = None):
        super().__init__(message or self.user_message)
        self.detail = message or self.user_message


class AuthError(AgentError):
    code = "AUTH"
    user_message = "Not authorised."


class PermissionDenied(AgentError):
    code = "PERMISSION_DENIED"
    user_message = "This agent token is not allowed to do that."


class BackendUnavailable(AgentError):
    code = "BACKEND_UNAVAILABLE"
    user_message = "SmartBudget backend is not reachable."


class CircuitOpen(AgentError):
    code = "CIRCUIT_OPEN"
    user_message = "SmartBudget backend is failing; calls are paused for a moment."


class BackendRejected(AgentError):
    code = "BACKEND_REJECTED"
    user_message = "SmartBudget rejected the request."


class ApprovalRequired(AgentError):
    code = "APPROVAL_REQUIRED"
    user_message = "A human must approve this transaction first."


class LLMUnavailable(AgentError):
    code = "LLM_UNAVAILABLE"
    user_message = "The language model is not reachable."
