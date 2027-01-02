"""One profile's chat memory and its eight callbacks: which events alert, what they say, and how a run stands."""
import functools
import logging
import time
import uuid

from . import VERSION, cards, chats, failures, host, keys, plaintext, sender, settings, silence, wire

log = logging.getLogger("hermeneus_alerts")

MARK = "_hermeneus_alerts_hook"      # how a serving copy sees that a profile has its own
HOOKS = ("pre_llm_call", "post_llm_call", "on_session_end", "pre_tool_call",
         "pre_approval_request", "subagent_start", "post_tool_call", "post_approval_response",
         "api_request_error", "pre_api_request", "pre_auxiliary_call")
NATIVE = frozenset(
    "telegram discord whatsapp whatsapp_cloud slack signal mattermost matrix homeassistant email sms "
    "dingtalk feishu wecom wecom_callback weixin bluebubbles qqbot yuanbao irc line teams google_chat "
    "ntfy simplex buzz photon raft a2a".split())
BOT_PLATFORMS = frozenset(("gui", "ios", "desktop", "tui"))
AUTOMATION = ("cron", "kanban")
MENDED = ("context_overflow", "payload_too_large", "long_context_tier")     # the host shortens the chat first, which takes a while
AWAY = ("timeout", "overloaded", "server_error")     # after its last try the host may wait and start over, five times
CHAT_ID_LIMIT = 256
TITLES = {"approval": "{} needs your OK", "clarify": "{} has a question", "turn_error": "{} stopped"}


def _prefixed(chat):
    return next((name for name in AUTOMATION if chat.startswith(name + "_")), None)


def _question(args):
    args = args if isinstance(args, dict) else {}
    many = args.get("questions")
    if isinstance(many, list) and many:
        first = many[0].get("question") if isinstance(many[0], dict) else many[0]
        more = f" (+{len(many) - 1} more)" if len(many) > 1 else ""
    else:
        first, more = args.get("question"), ""
    text = first.strip() if isinstance(first, str) else ""
    return text + more if text else "Your bot has a question."


def _prepare(event, address):
    """Runs on the sender thread: keys, redaction, plain text, sealing."""
    try:
        install_key, preview_key = keys.load()
    except keys.LockBusy:
        log.warning("alert dropped: %s", keys.LockBusy.__name__)
        return None
    except keys.KeyProblem as error:
        log.debug("alert dropped: %s", type(error).__name__)
        return None
    if event.kind == "approval":      # a command is shown as typed, minus secrets
        event.subtitle, event.body = host.redact(event.subtitle), host.redact(event.body)
    else:
        event.subtitle = plaintext.markdown_to_plain(event.subtitle)
        event.body = plaintext.markdown_to_plain(event.body)
    for field, limit in (("title", 80), ("subtitle", 120), ("body", 400), ("bot_name", 80)):
        setattr(event, field, plaintext.cut(plaintext.one_line(getattr(event, field)), limit))
    headers = {"Authorization": "Bearer " + install_key, "Content-Type": "application/json",
               "User-Agent": "hermeneus-alerts-plugin/" + VERSION}
    return address.rstrip("/") + "/notify", headers, wire.request_body(event, install_key, preview_key)


class ProfileAlerts:
    def __init__(self, profile, plugin_dir):
        self.profile = "" if profile == "default" else profile
        self.plugin_dir = plugin_dir
        self.sender = sender.Sender()
        self.platforms = chats.Memory()
        self.replies = chats.Memory()
        self.warned = chats.Memory()
        self._modes = None
        self.hooks = {name: self._guarded(getattr(self, "_" + name)) for name in HOOKS}

    @staticmethod
    def _guarded(method):
        """Never raises and never returns: a result could change the prompt or block a tool."""
        @functools.wraps(method)
        def hook(**kwargs):
            try:
                method(**kwargs)
            except (Exception, SystemExit) as error:
                log.warning("alert dropped: %s", type(error).__name__)

        setattr(hook, MARK, True)
        del hook.__wrapped__       # the host must see **kwargs, or it narrows what it passes
        return hook

    # chat memory

    def _chat(self, session_id, platform=None):
        """The usable chat id, remembering its platform when one is given."""
        if not isinstance(session_id, str) or not session_id:
            return None
        if len(session_id) > CHAT_ID_LIMIT:
            if not self.warned.get(hash(session_id)):
                self.warned[hash(session_id)] = True
                log.warning("no alerts for a chat whose id is longer than %d characters", CHAT_ID_LIMIT)
            return None
        name = str(platform or "").strip().lower()
        if name:
            if self.platforms.get(session_id) is None:
                log.info("chat %s: platform %s, source %s", session_id, name, self._source(name))
            self.platforms[session_id] = name
        return session_id

    @staticmethod
    def _source(platform):
        if platform in BOT_PLATFORMS:
            return "bot"
        return "webui" if platform == "webui" else "other"

    def _route(self, chat):
        """(source, is subagent, automation setting or None), or None for no alert."""
        platform = self.platforms.get(chat) if chat else None
        if not platform or platform in NATIVE:
            return None
        child = chats.children.get(chat)
        if platform in AUTOMATION:
            automation = platform
        elif _prefixed(chat) or child == "never":
            return None
        else:
            automation = child or None
        return self._source(platform), child is not None or platform == "subagent", automation

    def _read_modes(self):
        self._modes = settings.automation_modes(self.plugin_dir)
        return self._modes

    # sending

    def _send(self, chat, kind, reference, body, subtitle="", request_id=""):
        route = self._route(chat)
        if not route:
            return
        source, is_subagent, automation = route
        if automation:
            mode = (self._modes or self._read_modes())[automation]
            if mode == "off" or (mode == "errors" and kind != "turn_error"):
                return
        address = settings.address()
        if not address:
            log.debug("no sender address; %s alert dropped", kind)
            return
        name = plaintext.one_line(host.bot_name(self.profile)) or "Hermes"
        event = wire.Event(
            kind=kind, session_id=chat, reference=str(reference or uuid.uuid4().hex), source=source,
            is_subagent=is_subagent, sent_at=int(time.time()), profile=self.profile, bot_name=name,
            title=TITLES.get(kind, "{}").replace("{}", name), subtitle=subtitle, body=body,
            request_id=request_id)
        self.sender.submit(sender.Job(kind, functools.partial(_prepare, event, address)))

    # callbacks

    def _pre_llm_call(self, session_id=None, platform=None, turn_id=None, **_):
        chat = self._chat(session_id, platform)
        if chat:
            self.replies.pop(chat)
            self._read_modes()
            cards.feeder.began(chat, turn_id)

    def _post_llm_call(self, session_id=None, platform=None, turn_id=None, assistant_response=None, **_):
        chat = self._chat(session_id, platform)
        if chat:
            cards.feeder.goes_on(chat, turn_id)
            self.replies[chat] = plaintext.message_text(assistant_response)

    def _on_session_end(self, session_id=None, platform=None, turn_id=None, completed=False,
                        failed=False, interrupted=False, turn_exit_reason=None, **_):
        chat = self._chat(session_id, platform)
        if not chat:
            return
        cards.feeder.ended(chat, turn_id)        # however it ended
        reply = self.replies.pop(chat)
        self._read_modes()
        if interrupted:
            return
        reason = str(turn_exit_reason or "")
        if failed:
            self._send(chat, "turn_error", turn_id, failures.plain(reason))
            return
        if not (completed or reason.startswith("max_iterations_reached")) or not reply:
            return
        route = self._route(chat)
        if not route or not reply.strip() or silence.is_silent(reply, automation=bool(route[2])):
            return
        self._send(chat, "reply", turn_id, silence.strip_marker(reply))

    def _pre_tool_call(self, tool_name=None, args=None, session_id=None, tool_call_id=None,
                       turn_id=None, **_):
        chat = self._chat(session_id)
        if tool_name != "clarify":
            cards.feeder.stepped(chat, turn_id)
            return
        cards.feeder.stands(chat, "question", turn_id)
        call = str(tool_call_id or "")
        self._send(chat, "clarify", call, _question(args), request_id=call)

    def _pre_approval_request(self, command=None, description=None, session_id=None, surface=None,
                              request_id=None, coalesced=False, turn_id=None, **_):
        if surface == "smart" or coalesced:
            return
        cards.feeder.stands(self._chat(session_id), "approval", turn_id)
        request = str(request_id or "")
        # The tool call id is no substitute: one call can ask twice.
        self._send(self._chat(session_id), "approval", request, str(command or ""),
                   subtitle=str(description or ""), request_id=request)

    def _post_tool_call(self, tool_name=None, session_id=None, turn_id=None, **_):
        if tool_name == "clarify":
            cards.feeder.stands(self._chat(session_id), "going", turn_id)

    def _post_approval_response(self, session_id=None, turn_id=None, **_):
        cards.feeder.stands(self._chat(session_id), "going", turn_id)

    def _pre_api_request(self, session_id=None, turn_id=None, **_):
        cards.feeder.goes_on(self._chat(session_id), turn_id)

    def _pre_auxiliary_call(self, session_id=None, turn_id=None, aux_task=None, **_):
        if aux_task == "compression":
            cards.feeder.shortens(self._chat(session_id), turn_id)

    def _api_request_error(self, session_id=None, platform=None, turn_id=None, retryable=None, reason=None,
                           retry_count=None, max_retries=None, **_):
        chat = self._chat(session_id, platform)
        last = isinstance(retry_count, int) and isinstance(max_retries, int) and retry_count + 1 >= max_retries
        if reason in MENDED or retryable and not last:
            wait = cards.RETRIES
        else:
            wait = cards.PARKED if reason in AWAY else cards.REFUSED
        cards.feeder.refused(chat, turn_id, wait,
                             lambda: self._send(chat, "turn_error", turn_id, failures.refused(reason)))

    def _subagent_start(self, parent_session_id=None, child_session_id=None, **_):
        child = self._chat(child_session_id)
        if not child:
            return
        parent = self._chat(parent_session_id) or ""
        platform = self.platforms.get(parent)
        follows = chats.children.get(parent) or ""
        if platform in AUTOMATION:
            follows = platform
        elif not follows and _prefixed(parent):
            follows = "never" if platform else _prefixed(parent)
        chats.children[child] = follows
