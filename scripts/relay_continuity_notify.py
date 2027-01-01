"""Outbound notification for relay_continuity (spec 265)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

if "relay_continuity_common" not in sys.modules:
    _SPEC = importlib.util.spec_from_file_location(
        "relay_continuity_common", Path(__file__).resolve().parent / "relay_continuity_common.py"
    )
    assert _SPEC and _SPEC.loader
    _MOD = importlib.util.module_from_spec(_SPEC)
    sys.modules["relay_continuity_common"] = _MOD
    _SPEC.loader.exec_module(_MOD)
from relay_continuity_common import (  # noqa: E402
    AGENTS,
    HOLD_REASONS,
    MISSION_ID_RE,
    OUTCOMES,
    PHASES,
    ROADMAP_PAUSES,
    SLACK_BOT_FILE,
    STOP_REASONS,
    WEBHOOK_FILE,
    devctx,
    iso,
    load_sibling,
    parse_ts,
)

# ---------------------------------------------------------------------------
# Outbound notification (Phase 2): fixed templates, allowlisted structured fields only

SAFE_MISSION_FILE_RE = re.compile(r"m-[a-zA-Z0-9_\-]{1,64}")

ISO_RE = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
FIELD_RULES: dict[str, Callable[[str], bool]] = {
    "session": lambda v: v == "none" or bool(re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", v)),
    "agent": lambda v: v in AGENTS,
    "from_agent": lambda v: v in AGENTS,
    "outcome": lambda v: v in OUTCOMES,
    "action": lambda v: v in ("switch", "retry", "wait", "hold", "idle", "notify"),
    "reason": lambda v: v in HOLD_REASONS + STOP_REASONS + ROADMAP_PAUSES,
    "reset_at": lambda v: v in ("none", "manual") or bool(re.fullmatch(ISO_RE, v)),
    "next_check_at": lambda v: v == "none" or bool(re.fullmatch(ISO_RE, v)),
    "claude_until": lambda v: v in ("none", "manual") or bool(re.fullmatch(ISO_RE, v)),
    "codex_until": lambda v: v in ("none", "manual") or bool(re.fullmatch(ISO_RE, v)),
    "argon_until": lambda v: v in ("none", "manual") or bool(re.fullmatch(ISO_RE, v)),
    "reset_source": lambda v: v in ("limits", "message", "estimate", "manual", "auth", "model_invalid"),
    "attempt": lambda v: bool(re.fullmatch(r"\d{1,4}", v)),
    "attempts": lambda v: bool(re.fullmatch(r"\d{1,6}", v)),
    "holds": lambda v: bool(re.fullmatch(r"\d{1,6}", v)),
    "count": lambda v: bool(re.fullmatch(r"\d{1,3}", v)),
    "sha": lambda v: bool(re.fullmatch(r"[0-9a-f]{7,40}", v)),
    "pr": lambda v: v == "none" or bool(re.fullmatch(r"\d{1,6}", v)),
    "phase": lambda v: v in PHASES,
    "mission": lambda v: bool(MISSION_ID_RE.fullmatch(v)),
    "task": lambda v: bool(re.fullmatch(r"\d{1,2}/\d{1,2}", v)),
    "owner": lambda v: v == "control-plane",
}
OPTIONAL_FIELDS = ("reset_at", "next_check_at", "claude_until", "codex_until", "argon_until", "pr")
EVENTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "supervisor_started": ("JarvisOS ha ripreso il lavoro.", ("session", "agent")),
    "supervisor_stopped": ("JarvisOS ha interrotto il lavoro.", ("session", "reason", "phase")),
    "provider_switched": ("JarvisOS ha cambiato assistente e continua il lavoro.", ("session", "from_agent", "agent", "outcome")),
    "provider_exhausted": ("Un assistente non è disponibile; JarvisOS prova a proseguire.", ("agent", "outcome", "reset_at", "reset_source")),
    "all_exhausted": ("Gli assistenti non sono disponibili; JarvisOS riprenderà quando possibile.", ("next_check_at",)),
    "turn_failed": ("Alcuni tentativi di lavoro di seguito non sono riusciti; JarvisOS riprova.", ("session", "agent", "outcome", "action")),
    "effects_parked": ("JarvisOS ha messo da parte un'operazione non verificabile e continua con il resto del lavoro.",
                       ("session", "agent", "count")),
    "hold": ("JarvisOS ha messo in pausa il lavoro e attende una decisione in Jarvis.", ("session", "reason", "attempt")),
    "circuit_open": ("JarvisOS ha sospeso i tentativi e attende una decisione in Jarvis.", ("session", "reason")),
    "turn_completed": ("JarvisOS ha completato un passaggio di lavoro.", ("session", "agent")),
    "master_advanced": ("Una modifica è stata integrata in JarvisOS.", ("sha", "pr")),
    "repl_turn_failed": ("Un tentativo interattivo non è riuscito; controlla la chat.", ("session", "agent", "outcome", "reset_at")),
    "repl_claude_dont_ask": ("La sessione interattiva potrebbe non poter eseguire comandi: controlla la chat.", ("session",)),
    "test": ("Prova delle notifiche di JarvisOS.", ()),
    "task_completed": ("JarvisOS ha completato una parte del lavoro richiesto.", ("mission", "task", "agent", "session")),
    "mission_completed": ("JarvisOS ha completato il lavoro richiesto.", ("mission", "task", "session")),
    "mission_waiting": ("JarvisOS è in attesa di poter proseguire.",
                        ("owner", "mission", "task", "agent", "reason", "next_check_at")),
    "mission_held": ("Il lavoro richiesto è in pausa e attende una decisione in Jarvis.",
                     ("owner", "mission", "task", "agent", "session", "reason")),
    "roadmap_paused": ("Il lavoro programmato è in pausa e attende una decisione in Jarvis.", ("owner", "reason")),
    "release_withheld": ("L'aggiornamento di JarvisOS è in attesa di decisione in Jarvis.", ("owner", "mission", "sha")),
    "provider_auth_expired": ("Autenticazione scaduta per l'assistente.", ("agent",)),
    "provider_model_invalid": ("Modello non riconosciuto per l'assistente; JarvisOS cambia assistente.", ("agent",)),
}

# Spec 490: Slack posts on its own only when the maintainer must do or decide something. Every other event reaches
# him through the digest; holds with an active mission and roadmap pauses are paged once by the observer's incidents.
PAGER_EVENTS = frozenset({"hold", "circuit_open", "release_withheld", "provider_auth_expired",
                          "provider_model_invalid", "repl_claude_dont_ask", "supervisor_stopped", "test"})
# Written out, not derived: a new event must be classified here or the pager test fails.
QUIET_EVENTS = frozenset({"all_exhausted", "effects_parked", "master_advanced", "mission_completed", "mission_held",
                          "mission_waiting", "provider_exhausted", "provider_switched", "repl_turn_failed",
                          "roadmap_paused", "supervisor_started", "task_completed", "turn_completed", "turn_failed"})


def pages(event: str, fields: dict[str, Any]) -> bool:
    """Whether an event is posted at once; `supervisor_stopped` only when the supervisor ended on an error."""
    if event == "supervisor_stopped":
        return fields.get("reason") == "error"
    return event in PAGER_EVENTS


AUTH_INSTRUCTIONS: dict[str, str] = {
    "claude": "claude (senza CLAUDE_CONFIG_DIR), poi /login",
    "codex": "codex login",
    "neon": "login agy sul sistema host",
    "argon": "login agy sul sistema host",
    "agy_opus": "login agy sul sistema host",
    "hydrogen": "login agy sul sistema host",
}


def render(event: str, fields: dict[str, Any]) -> str | None:
    """Fixed template text, or None when any field is missing, unexpected or fails its validator."""
    if event not in EVENTS:
        return None
    title, allowed = EVENTS[event]
    if set(fields) - set(allowed):
        return None
    for key in allowed:
        value = fields.get(key)
        if value is None and key in OPTIONAL_FIELDS:
            value = "none"
        if value is None:
            return None
        value = str(value)
        if event == "release_withheld" and key == "mission":
            if not (MISSION_ID_RE.fullmatch(value) or SAFE_MISSION_FILE_RE.fullmatch(value)):
                return None
        elif not FIELD_RULES[key](value):
            return None
    if event == "provider_auth_expired":
        agent = str(fields["agent"])
        instr = AUTH_INSTRUCTIONS.get(agent, "login agy sul sistema host")
        text = f"Autenticazione scaduta per {agent}. Per ripristinare: {instr}."
    elif event == "provider_model_invalid":
        agent = str(fields["agent"])
        text = f"Modello non riconosciuto per {agent}; l'agente è in pausa per 6 ore e JarvisOS prosegue con un altro assistente."
    else:
        text = title
    return None if devctx.find_secret(text) else text


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201 - stdlib signature
        raise urllib.error.HTTPError(req.full_url, code, "redirect rejected", headers, fp)


# Proxies disabled and redirects rejected: the webhook body only ever reaches hooks.slack.com directly.
_WEBHOOK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _RejectRedirects())
_SLACK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _RejectRedirects())


def load_slack_bot(path: Path = SLACK_BOT_FILE) -> dict[str, str] | None:
    """A host-only credential file; reject symlinks and any permissions beyond 0600."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, encoding="utf-8") as handle:
            st = os.fstat(handle.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o777 != 0o600:
                return None
            raw = handle.read(8193) if st.st_size <= 8192 else ""
            data = json.loads(raw) if len(raw) <= 8192 and raw else None
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(data, dict) or not all(isinstance(data.get(k), str) and data[k] for k in
                                               ("bot_token", "channel_id", "maintainer_user_id")):
        return None
    return {k: data[k] for k in ("bot_token", "channel_id", "maintainer_user_id")}


def slack_api(method: str, config: dict[str, str], params: dict[str, Any], *, opener: Any = _SLACK_OPENER,
              timeout: float = 10.0, base_url: str = "https://slack.com/api/") -> dict[str, Any] | None:
    """Only fixed Slack Web API methods; no response or exception containing credentials escapes."""
    if (method not in ("chat.postMessage", "conversations.history", "conversations.replies")
            or base_url != "https://slack.com/api/"):
        return None
    url = f"{base_url}{method}"
    parts = urllib.parse.urlsplit(url)
    if (parts.scheme != "https" or parts.hostname != "slack.com" or parts.port is not None
            or parts.username or parts.password or not parts.path.startswith("/api/")
            or parts.query or parts.fragment):
        return None
    request = urllib.request.Request(url, data=urllib.parse.urlencode(params).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {config['bot_token']}",
                                              "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with opener.open(request, timeout=timeout) as response:
            data = json.loads(response.read(1 << 20))
        return data if isinstance(data, dict) and data.get("ok") is True else None
    except Exception:  # noqa: BLE001 - credentials and Slack responses must never escape to logs
        return None


def slack_post(config: dict[str, str], text: str, *, thread_ts: str | None = None,
               api: Callable[..., dict[str, Any] | None] = slack_api) -> str | None:
    params = {"channel": config["channel_id"], "text": text}
    if thread_ts:
        params["thread_ts"] = thread_ts
    result = api("chat.postMessage", config, params)
    ts = result.get("ts") if result else None
    return ts if isinstance(ts, str) and ts else None


def mention_urgent(kind: str, text: str, bot: dict[str, str] | None) -> str:
    if bot and kind.startswith(("question|", "alert|")):
        return f"<@{bot['maintainer_user_id']}> {text}"
    return text


def _converse(obs: dict[str, Any], config: dict[str, str], root: Path, repo: Path, observe: Any, now: datetime,
              message: dict[str, Any], root_ts: str | None, sent: dict[str, str], *, api: Callable[..., Any],
              post: Callable[..., str | None], talk: Callable[..., dict[str, Any] | None]) -> bool:
    """One maintainer message: reply, close the questions it answers, hand the rest to the coordinator. When the model
    call fails the message is still recorded word for word. False only when recording must be retried."""
    words, ts = str(message.get("text") or "").strip(), message["ts"]
    thread = root_ts or ts
    obs.setdefault("slack_threads", {})[thread] = iso(now)

    def say(text: str) -> None:
        parts = _reply_parts(text)
        pending = obs.setdefault("slack_pending_confirmations", [])
        if any(item.get("thread_ts") == thread for item in pending):
            pending.append({"thread_ts": thread, "attempts": 0, "first_failed_at": iso(now), "parts": parts})
            return
        for index, part in enumerate(parts):
            if post(config, part, thread_ts=thread, api=api) is None:
                pending.append({"thread_ts": thread, "attempts": 1, "first_failed_at": iso(now), "parts": parts[index:]})
                return

    if not words:
        if message.get("files"):
            say("Non riesco ancora ad aprire vocali o allegati: scrivimelo a parole.")
        return True
    if devctx.find_secret(words):
        say("Nel messaggio c'è qualcosa che sembra una password o una chiave: non l'ho registrato. Cancellalo e riscrivilo senza.")
        return True
    questions = observe.parse_open_questions(devctx.read_ledger(devctx.default_env(repo)))
    asked = next((qid for qid, posted in sent.items() if posted == root_ts and any(q["id"] == qid for q in questions)), None)
    history = [("Maintainer", words)]
    if root_ts:
        page = api("conversations.replies", config, {"channel": config["channel_id"], "ts": root_ts, "limit": 100})
        earlier = [m for m in (page or {}).get("messages") or [] if isinstance(m, dict) and str(m.get("ts") or "") < ts
                   and not devctx.find_secret(str(m.get("text") or ""))]
        history = [("Maintainer" if m.get("user") == config["maintainer_user_id"] else "JarvisOS",
                    str(m.get("text") or "")) for m in earlier] + history
    try:
        outcome = talk(history=history, questions=questions)
    except Exception:  # noqa: BLE001 - whatever the model call does, the message is still recorded below
        outcome = None
    received = ("Ricevuto, l'ho registrato come tua risposta." if asked else
                "Ricevuto. L'ho passato al coordinatore parola per parola.")
    if outcome is None:
        outcome = {"reply": received, "answers": [asked] if asked else [], "hand_over": not asked, "understood": ""}
    # Model text leaves the machine only through the same scrubber as every other message.
    lines = [observe.clean(line) if line.strip() else "" for line in outcome["reply"].splitlines()]
    reply = received if None in lines else "\n".join(lines)
    understood = "" if devctx.find_secret(outcome["understood"]) else outcome["understood"]
    for qid in outcome["answers"]:  # before the directive: a retry finds these closed and repeats nothing
        result = observe.record_answer(root, repo, qid, words, source="Slack", author="maintainer (slack)", slack_verified=True)
        if result["state"] != "ok" and result.get("reason") != "question_not_open":
            return False
    try:
        if outcome["hand_over"]:
            said = "\n\n".join(text for speaker, text in history if speaker == "Maintainer")
            devctx.record_directive(devctx.default_env(repo), load_talk().handover(said, understood),
                                    source="Slack", supersedes=None, author="maintainer (slack)", slack_words=said)
    except OSError:
        return False
    except ValueError:  # refused for good: a retry would only block the messages after it
        say("Non sono riuscito a registrare questo messaggio: riscrivilo più corto, per favore.")
        return True
    say(reply)
    return True


def load_talk() -> Any:
    return load_sibling("slack_talk", "slack_talk.py")


def poll_slack_questions(obs: dict[str, Any], config: dict[str, str], root: Path, repo: Path, observe: Any,
                         now: datetime, *, api: Callable[..., dict[str, Any] | None] = slack_api,
                         post: Callable[..., str | None] = slack_post,
                         talk: Callable[..., dict[str, Any] | None] | None = None) -> None:
    """Poll sent question threads and channel messages, with durable per-stream cursors. With `talk`, every
    maintainer message gets a real reply and what matters reaches the coordinator (`_converse`)."""
    last = parse_ts(obs.get("last_slack_poll"))
    if last is not None and now - last < timedelta(seconds=30):
        return
    obs["last_slack_poll"] = iso(now)
    sent = {qid: ts for qid, ts in obs.get("sent_questions", {}).items()
            if isinstance(ts, str) and re.fullmatch(r"\d+\.\d+", ts)}
    open_ids = {q["id"] for q in observe.parse_open_questions(devctx.read_ledger(devctx.default_env(repo)))}
    start_ts = obs.setdefault("slack_started_ts", f"{now.timestamp():.6f}")
    cursors = obs.setdefault("slack_cursors", {})
    pending = obs.setdefault("slack_pending_confirmations", [])
    confirmation = "Ricevuto, l'ho registrato come tua risposta."
    remaining = []
    blocked_threads: set[str] = set()
    talked: list[str] = []
    for item in pending:
        thread_ts = item["thread_ts"]
        if thread_ts in blocked_threads:
            remaining.append(item)
            continue
        raw_parts = item.get("parts")
        if isinstance(raw_parts, list):
            parts = [chunk for p in raw_parts if isinstance(p, str) for chunk in _reply_parts(p)]
        else:
            parts = _reply_parts(item.get("text") or confirmation)
        for index, part in enumerate(parts):
            if post(config, part, thread_ts=thread_ts, api=api) is None:
                if index > 0 or isinstance(raw_parts, list) or len(parts) > 1:
                    item["parts"] = parts[index:]
                    item.pop("text", None)
                if not item.get("attempts"):
                    item["first_failed_at"] = iso(now)
                item["attempts"] = int(item.get("attempts") or 0) + 1
                remaining.append(item)
                blocked_threads.add(thread_ts)
                break
    pending[:] = remaining

    def handle(message: dict[str, Any], root_ts: str | None) -> bool:
        ts = message.get("ts")
        if not isinstance(ts, str):
            return True
        if (message.get("channel", config["channel_id"]) != config["channel_id"]
                or message.get("user") != config["maintainer_user_id"] or message.get("bot_id")
                or message.get("subtype") not in ((None, "file_share") if talk is not None else (None,))):
            return True
        answer = message.get("text")
        if talk is not None:
            if len(talked) >= 3:
                return False  # the rest waits for the next poll: a reply can take minutes and the watch has other duties
            talked.append(message["ts"])
            return _converse(obs, config, root, repo, observe, now, message, root_ts, sent, api=api, post=post, talk=talk)
        if not isinstance(answer, str) or not 1 <= len(answer) <= 1000 or devctx.find_secret(answer):
            return True
        answer = answer.strip()
        if not answer:
            return True
        questions = observe.parse_open_questions(devctx.read_ledger(devctx.default_env(repo)))
        if root_ts:
            qid = next((qid for qid, posted in sent.items() if posted == root_ts
                        and any(q["id"] == qid for q in questions)), None)
            if qid is None:
                return True
        elif len(questions) == 1:
            qid = questions[0]["id"]
            posted = sent.get(qid)
            if posted is None or re.fullmatch(r"\d+\.\d+", ts) is None or Decimal(ts) <= Decimal(posted):
                return True
        else:
            reply = ("Rispondi nel thread della domanda." if questions else "Non ci sono domande aperte. Per parlarne, scrivi al coordinatore dall'app Claude.")
            return post(config, reply, thread_ts=ts, api=api) is not None
        result = observe.record_answer(root, repo, qid, answer, source="Slack", author="maintainer (slack)", slack_verified=True)
        if result["state"] != "ok":
            return result.get("reason") == "question_not_open"
        reply_ts = root_ts or ts
        queued = any(item.get("thread_ts") == reply_ts for item in pending)
        if queued or post(config, confirmation, thread_ts=reply_ts, api=api) is None:
            pending.append({"qid": qid, "thread_ts": reply_ts, "attempts": 0 if queued else 1,
                            "first_failed_at": iso(now)})
        return True

    streams = [("history", None, min(sent.values(), default=start_ts))] + [
        (f"thread:{ts}", ts, ts) for qid, ts in sent.items() if qid in open_ids]  # answered threads: no more calls
    if talk is not None:  # a conversation stays open for three days after its last message
        threads = obs.setdefault("slack_threads", {})
        for ts in [ts for ts, seen in threads.items() if (at := parse_ts(seen)) is None or now - at > timedelta(days=3)]:
            del threads[ts]
        known = {ts for _, ts, _ in streams}
        streams += [(f"thread:{ts}", ts, ts) for ts in list(threads) if ts not in known]
    for key, thread_ts, initial in streams:
        cursor = cursors.get(key, initial)
        params = {"channel": config["channel_id"], "oldest": cursor, "limit": 100}
        if thread_ts:
            params["ts"] = thread_ts
        messages: list[dict[str, Any]] = []
        page_cursors: set[str] = set()
        for _ in range(100):
            result = api("conversations.replies" if thread_ts else "conversations.history", config, params)
            if result is None or not isinstance(result.get("messages"), list):
                messages = []
                break
            messages.extend(m for m in result["messages"] if isinstance(m, dict))
            next_page = (result.get("response_metadata") or {}).get("next_cursor")
            if not result.get("has_more") and not next_page:
                break
            if not isinstance(next_page, str) or not next_page or next_page in page_cursors:
                messages = []
                break
            page_cursors.add(next_page)
            params["cursor"] = next_page
        else:
            messages = []  # leave the durable cursor unchanged if Slack has more than the bounded batch
        if not messages:
            continue
        for message in sorted(messages, key=lambda m: m.get("ts", "")):
            if not isinstance(message, dict) or not isinstance(message.get("ts"), str) or message["ts"] <= cursor:
                continue
            # History observes thread roots only; replies are handled by their own stream.
            if not thread_ts and message.get("thread_ts") and message["thread_ts"] != message["ts"]:
                cursors[key] = message["ts"]
                continue
            if not handle(message, thread_ts):
                break
            cursors[key] = message["ts"]


def _valid_webhook_url(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (parts.scheme == "https" and parts.hostname == "hooks.slack.com" and port is None
            and parts.username is None and parts.password is None and parts.path.startswith("/services/")
            and not parts.query and not parts.fragment)


def post_webhook(text: str, *, webhook_file: Path = WEBHOOK_FILE, timeout: float = 10.0) -> str | None:
    """POST to the incoming webhook. Returns None on success, else an error class (never the URL)."""
    try:
        url = webhook_file.read_text().strip()
    except OSError:
        return "webhook_missing"
    if not _valid_webhook_url(url):
        return "webhook_invalid"
    request = urllib.request.Request(url, data=json.dumps({"text": text}).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with _WEBHOOK_OPENER.open(request, timeout=timeout) as response:
            response.read(256)
        return None
    except urllib.error.HTTPError as exc:
        return f"http_{exc.code}"
    except Exception as exc:  # noqa: BLE001 - delivery must never raise into the supervisor
        return type(exc).__name__


# cap: Slack cuts a message longer than 40,000 characters (docs.slack.dev/changelog/2018-truncating-really-long-messages): a longer
# text goes out in several messages.
SLACK_MESSAGE_LIMIT = 40_000
# cap: Slack chat.postMessage recommends at most 4,000 characters in `text` (https://docs.slack.dev/reference/methods/chat.postMessage):
# longer conversational replies go out in several ordered thread messages.
SLACK_POST_MESSAGE_LIMIT = 4_000


def _reply_parts(text: str, limit: int = SLACK_POST_MESSAGE_LIMIT) -> list[str]:
    """Split text into ordered parts of at most `limit` characters without dropping or altering a character."""
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    rest = text
    while len(rest) > limit:
        at = rest.rfind("\n", 1, limit)
        if at <= 0 or not rest[:at].strip() or not rest[at + 1:].strip():
            at = rest.rfind(" ", 1, limit)
        if at <= 0 or not rest[:at].strip() or not rest[at + 1:].strip():
            at = limit
        else:
            at += 1
        parts.append(rest[:at])
        rest = rest[at:]
    parts.append(rest)
    return parts


def message_parts(text: str) -> list[str]:
    parts: list[str] = []
    while len(text) > SLACK_MESSAGE_LIMIT:
        at = text.rfind("\n", 1, SLACK_MESSAGE_LIMIT)
        at = at if at > 0 else SLACK_MESSAGE_LIMIT
        parts.append(text[:at])
        text = text[at:].lstrip("\n")
    return [*parts, text]


class Notifier:
    def __init__(self, state: dict[str, Any], *, sender: Callable[[str], str | None] | None,
                 log: Callable[[str], None], max_per_hour: int = 12,
                 dedupe: timedelta = timedelta(hours=6)):
        self.state = state
        self.sender = sender
        self.log = log
        self.max_per_hour = max_per_hour
        self.dedupe = dedupe

    def send(self, event: str, now: datetime, *, dedupe_key: str | None = None, **fields: Any) -> bool:
        if self.sender is None or not pages(event, fields):
            return False
        notify = self.state["notify"]
        text = render(event, fields)
        if text is None:
            notify["dropped"] = notify.get("dropped", 0) + 1
            self.log(f"notify: dropped {event} (field validation)")
            return False
        key = hashlib.sha256((dedupe_key or f"{event}|{json.dumps(fields, sort_keys=True)}").encode()).hexdigest()[:20]
        return self._post(event, text, key, now, {"event": event, "fields": fields, "key": key})

    def send_text(self, kind: str, text: str, now: datetime) -> bool:
        """A semantic message composed by `relay_observe` (spec 205): same secret check, dedupe on `kind`, rate
        limit, failure accounting and single retry as the fixed templates."""
        if self.sender is None:
            return False
        if not text or devctx.find_secret(text):
            self.state["notify"]["dropped"] = self.state["notify"].get("dropped", 0) + 1
            self.log("notify: dropped semantic message (validation)")
            return False
        key = hashlib.sha256(kind.encode()).hexdigest()[:20]
        return self._post(kind.split("|", 1)[0], text, key, now, None)  # the observer re-sends until delivered

    def _post(self, event: str, text: str, key: str, now: datetime, retry: dict[str, Any] | None) -> bool:
        notify = self.state["notify"]
        last = parse_ts(notify["sent"].get(key))
        if last and now - last < self.dedupe:
            return False
        window = [t for t in notify["window"] if (ts := parse_ts(t)) and now - ts < timedelta(hours=1)]
        if len(window) >= self.max_per_hour:
            notify["window"] = window
            notify["dropped"] = notify.get("dropped", 0) + 1
            self.log(f"notify: rate-limited {event}")
            return False
        error = self._deliver(text, key)
        if error:
            notify["failures"] = notify.get("failures", 0) + 1
            notify["retry"] = retry if notify.get("retry") is None else notify["retry"]
            self.log(f"notify: delivery failed ({error})")
            return False
        window.append(iso(now))
        notify["window"] = window
        notify["sent"][key] = iso(now)
        notify["sent"] = {k: v for k, v in notify["sent"].items() if (ts := parse_ts(v)) and now - ts < timedelta(days=8)}
        return True

    def retry_pending(self, now: datetime) -> None:
        notify = self.state["notify"]
        pending = notify.get("retry")
        if not pending or self.sender is None:
            return
        notify["retry"] = None  # at most one retry; dropped afterwards whatever happens
        window = [t for t in notify["window"] if (ts := parse_ts(t)) and now - ts < timedelta(hours=1)]
        if len(window) >= self.max_per_hour:
            notify["window"] = window
            notify["dropped"] = notify.get("dropped", 0) + 1
            self.log(f"notify: rate-limited retry of {pending['event']}")
            return
        text = render(pending["event"], pending["fields"])
        if text and not self._deliver(text, pending["key"]):
            notify["sent"][pending["key"]] = iso(now)
            notify["window"] = window + [iso(now)]

    def _deliver(self, text: str, key: str) -> str | None:
        """Send every part; after a failure the next attempt starts from the part that failed."""
        partly = self.state["notify"].setdefault("partly_sent", {})
        try:
            if not self.sender:
                return "no_sender"
            for index, part in enumerate(message_parts(text)):
                if index < partly.get(key, 0):
                    continue
                if error := self.sender(part):
                    return error
                partly[key] = index + 1
            partly.pop(key, None)
            return None
        except Exception as exc:  # noqa: BLE001
            return type(exc).__name__


