"""Private operator folders for a read-only local chat. Never accept a root from the model."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from app.modules.ai.agent_contracts import CapabilityGrantRef


def document_roots() -> dict[str, Path]:
    """The launcher supplies a private JSON object mapping short names to absolute directories."""
    try:
        raw = json.loads(os.getenv("JARVISOS_DOCUMENT_ROOTS", "{}"))
    except ValueError:
        return {}
    if not isinstance(raw, dict) or len(raw) > 48:
        return {}
    roots: dict[str, Path] = {}
    for alias, value in raw.items():
        if not re.fullmatch(r"[\w-][\w .-]{0,62}", alias) or not isinstance(value, str) or "\0" in value:
            return {}
        path = Path(value)
        if (not path.is_absolute() or len(path.parts) < 3 or ".." in path.parts
                or path.parts[1] in {"dev", "proc", "sys", "run", "etc", "root"}
                or path == Path.home() or (path.parts[1] == "mnt" and len(path.parts) < 4)):
            return {}
        roots[alias] = path
    return roots


def _portable(text: str) -> str:
    text = text.replace("\\", "/")
    text = re.sub(r"(?i)file:/+(?=[a-z]:/)", "", text)
    text = re.sub(r"(?i)(?<!/)(?:file:)?/{2,}wsl[.]localhost/[^/]+/", "/", text)
    text = re.sub(r"(?i)file:/+", "/", text)
    text = re.sub(r"(?i)(?:^|(?<=\s)|(?<=/))([a-z]):/", lambda m: "/mnt/" + m[1].lower() + "/", text)
    return text.replace("~/", Path.home().as_posix() + "/").replace("%20", " ")


def project_branches(prompt: str, roots: dict[str, Path]) -> list[str]:
    """A project name selects its named branches, never a new directory."""
    text = _portable(prompt).casefold()
    names = {alias: re.split(r"[-_ .]", alias.casefold(), maxsplit=1)[0] for alias in roots}
    matched = {key for key in names.values() if len(key) >= 3 and
               re.search(rf"(?<![\w-]){re.escape(key)}(?!\w)", text)}
    return [alias for alias, key in names.items() if key in matched]


def document_request(prompt: str) -> bool:
    roots = document_roots()
    if not roots:
        return False
    if work_report(prompt):
        return True
    text = _portable(prompt).casefold()
    if re.search(r"^/files?\b|\b(?:file locali|documenti locali|local files|file del (?:mio )?pc)\b", text):
        return True
    if any(path.as_posix().casefold() in text or re.search(rf"(?<![\w-]){re.escape(alias.casefold())}/", text)
           for alias, path in roots.items()):
        return True
    if re.search(r"\b(?:sul web|online|internet|https?://)\b", text):
        return False
    if not project_branches(text, roots):
        return False
    return bool(re.search(
            r"\b(?:accesso|acced\w*|vedi|visionare|consult\w*|archivi\w*|report|relazioni|"
            r"legg\w*|apri\w*|cerca\w*|trova\w*|cartell\w*|file|document\w*|read|folder|find|vault|fonti|materiali (?:hai|disponibili|puoi|raccolti|del progetto)|"
            r"(?:hai|trovi|leggi|vedi) (?:i |dei )?materiali|(?:cosa|che cosa) (?:sai|abbiamo|hai|c[’']è)|"
            r"quali materiali (?:ci sono|abbiamo|sono disponibili)|(?:puoi|riesci a) (?:vedere|aprire|leggere))\b", text))


def relative_document_path(value: str, roots: dict[str, Path]) -> str:
    """Translate a pasted local path only if a configured root contains it. Never open it here."""
    text = _portable(value)
    for alias, path in sorted(roots.items(), key=lambda pair: -len(pair[1].parts)):
        for prefix in (path.as_posix(), alias):
            if text[:len(prefix)].casefold() == prefix.casefold() and text[len(prefix):len(prefix)+1] in {"", "/"}:
                return alias + text[len(prefix):]
    return value


def documents_only(grants: dict[str, CapabilityGrantRef]) -> bool:
    return any(g.constraints.get("local_documents") is True for g in grants.values())


def document_tool(tool: dict[str, Any]) -> dict[str, Any]:
    """Narrow the existing broker schema to the one scope the current grant allows."""
    from copy import deepcopy

    result = deepcopy(tool)
    function = result["function"]
    function["description"] = "Read local documents by folder alias, list names or search content."
    props = function["parameters"]["properties"]
    props.pop("scope", None)
    props.pop("pack_id", None)
    props["op"]["enum"] = ["list", "read", "search"]
    return result


def work_report(prompt: str) -> bool:
    """Explicit local status intent. A bare time adverb must not privatise an ordinary chat."""
    text = " ".join(prompt.casefold().split())
    # Requests to reorder, pause, resume, add, or close items in the supervisor queue need write-capable queue tools,
    # not the read-only local-documents chat mode.
    if re.search(
        r"\b(?:sposta|riordina|priorit[àa]|metti in cima|metti in pausa|sblocca|riprendi|"
        r"aggiungi|inserisci|chiudi|archivia|modifica|cambia)\b.{0,50}\b(?:coda|direttiv[ae]|impegni|supervisor|lane)\b",
        text,
    ):
        return False
    if re.search(r"\b(?:risultat[oi]|esito|come procede|a che punto|stato|avanzamento|file|report|rapporto|"
                 r"cosa ha prodotto|ha finito|dove trovo)\b", text) and not re.search(r"\b(?:sul web|online)\b", text):
        from app.modules.agents.hermes.work_results import named_report

        if named_report(text):
            return True
    if re.search(r"\bj-\d{8}t\d{6}z-[0-9a-f]{6}\b", text):
        return True
    if re.search(r"\b(?:cosa sta succedendo|cosa gira|cosa è in esecuzione|quali lavori (?:hai|sono|stanno)|"
                 r"aggiorna (?:lo stato|i risultati)|lavori (?:in corso|conclusi|terminati|attivi|recenti)|risultati (?:dei|del) (?:lavori|lavoro|job)|"
                 r"(?:file|rapporti|risultati) (?:prodotti|generati)|dove (?:hai|sono|trovo|si trovano) .{0,40}"
                 r"(?:risultat[oi]|report|rapport[oi])|(?:risultat[oi]|report|rapport[oi]) (?:del |dell[’']|della )"
                 r"(?:analisi|lavoro|job|batch|ricerca|simulazione)|job (?:attivi|recenti|in corso))\b", text):
        return True
    if re.search(r"\b(?:coding runtime|pannello adesso|runtime adesso|adesso nel runtime|"
                 r"registro (?:(?:delle|degli) )?(?:direttive|impegni)|cosa (?:mostra adesso|sta girando)|"
                 r"quali (?:lavori|processi|attività) (?:sono )?in corso|runtime status|"
                 r"direttive (?:(?:sono|restano|ancora) )*(?:aperte|chiuse|da fare|in sospeso))\b", text):
        return True
    subject = (r"(?:supervisore?|runtime|jarvis|direttiv[ae]|lavor[oi]|job|analisi|elaborazione|"
               r"registro|batch|agenti|attività|task|worker|modello locale|simulazion[ei]|ricerc[ah]e?)\b")
    return bool(
        re.search(r"\b(?:stato|status|avanzamento|progress|rendiconto) (?:d(?:el|ei|egli|elle|ella) |dell['’])?"
                  + subject, text)
        or (re.search(r"\b(?:a che punto|in corso|come procede|aggiornami|cosa (?:sta|stai) facendo)\b", text)
            and re.search(r"\b" + subject, text))
        or re.search(r"\b(?:finito|terminat[oa]) (?:il |la |l['’])" + subject, text)
    )
