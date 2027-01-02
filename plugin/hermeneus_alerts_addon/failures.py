"""Why a run stopped, in words for a person. The host's own word, such as `all_retries_exhausted_no_response`, is never sent:
some of them carry up to 80 characters of a raw error."""

OTHER = "Something went wrong on your server. Open the chat to see why."
WORDS = (
    ("all_retries_exhausted", "The model did not answer, even after several tries."),
    ("empty_response_exhausted", "The model sent back nothing, even after several tries."),
    ("partial_stream_recovery", "The reply was cut off partway."),
    ("context_compression", "This chat has outgrown its model, and it could not be shortened. Start a new chat."),
    ("ollama_runtime_context_too_small", "Your own model is set up for shorter chats than this one."),
    ("compaction_handoff", "This chat could not be shortened to go on. Start a new chat."),
    ("error_near_max_iterations", "It ran into an error at the end of its steps."),
    ("max_iterations", "It used all the steps it may take for one message."),
    ("budget_exhausted", "It used all it may spend on one message."),
    ("review_input_budget_exhausted", "There was too much to review at once."),
    ("guardrail_halt", "A safety rule on your server stopped it."),
    ("session_persistence_failed", "Your server could not save the chat. It may be out of space."),
    ("interpreter_shutdown", "Hermes was shut down while it worked."),
    ("interrupted_by_system", "Hermes stopped it."),
    ("redirect_restart_limit", "It had to start over too many times."),
    ("rebuilt_restart_limit", "It had to start over too many times."),
)


def plain(reason):
    reason = str(reason or "").strip().lower()
    return next((words for start, words in WORDS if reason.startswith(start)), OTHER)


REFUSALS = {
    "auth": "The model's provider did not accept your server's key.",
    "billing": "The account at the model's provider has run out of credit.",
    "rate_limit": "The model's provider has had too many requests. Try again later.",
    "overloaded": "The model is too busy right now. Try again later.",
    "timeout": "The model did not answer in time.",
    "server_error": "The model's provider has a problem of its own.",
    "invalid_response": "The model sent back nothing your server could use.",
    "context_overflow": WORDS[3][1],
    "model_not_found": "Your server asks for a model that its provider does not have.",
    "model_entitlement": "Your account may not use this model.",
    "content_policy_blocked": "The model declined to answer this.",
}
REFUSALS.update(auth_permanent=REFUSALS["auth"], upstream_rate_limit=REFUSALS["rate_limit"], payload_too_large=REFUSALS["context_overflow"],
                long_context_tier=REFUSALS["context_overflow"])


def refused(reason):
    """For a request to the model that failed for good, by the host's name for the cause."""
    return REFUSALS.get(str(reason or "").strip().lower(), "The model's provider sent back an error. Open the chat to see why.")
