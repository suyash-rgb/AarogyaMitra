"""Conversation Memory & Bounded Context Injection Service.

Manages per-device conversation history, activity TTL (1 hour), sliding turn cap
(last 4 turns), entity carry-over, and topic-shift isolation.

Currently backed by an in-memory cachetools.TTLCache because Valkey/Docker is not
running locally during development, with optional PostgreSQL durability.
"""

import copy
import datetime
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from cachetools import TTLCache
from sqlalchemy import delete, desc, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.conversation import Conversation, ConversationMessage

logger = logging.getLogger(__name__)

# Scheme intents vs non-scheme intents for topic-shift isolation
SCHEME_INTENTS = {"GOVT_SCHEME_ELIGIBILITY", "GOVT_SCHEMES_DISCOVERY"}
HARD_RESET_INTENTS = {"EMERGENCY_CRITICAL"}


def resolve_conversation_id(device_id: Optional[str], conversation_id: Optional[str]) -> str:
    """Resolve explicit conversation UUID or fall back to an active per-device default thread."""
    if conversation_id and conversation_id.strip():
        return conversation_id.strip()
    clean_device = (device_id or "anonymous-device").strip()
    return f"default-{clean_device}"


class ConversationMemoryService:
    """Thread-safe in-memory conversation window with hooks for Valkey & Postgres persistence."""

    def __init__(self) -> None:
        self.max_turns: int = getattr(settings, "CONTEXT_MAX_TURNS", 4)
        self.inactivity_ttl: int = getattr(settings, "CONTEXT_INACTIVITY_TTL_SECONDS", 3600)
        self.max_chars: int = getattr(settings, "CONTEXT_MAX_CHARS", 12000)

        # In-memory session store (TTL = 1 hour = 3600s).
        # TODO (Valkey Migration): Replace / mirror self._memory_sessions with Valkey via
        # cache_service._valkey_client using key:
        #     f"conv:{device_id}:{conversation_id}"
        # stored as JSON with EXPIRE = self.inactivity_ttl (3600s) refreshed on every turn:
        #     cache_service._valkey_client.setex(valkey_key, self.inactivity_ttl, json.dumps(session_data))
        self._memory_sessions: TTLCache = TTLCache(maxsize=2000, ttl=self.inactivity_ttl)

    @staticmethod
    def _session_key(device_id: str, conversation_id: str) -> str:
        return f"{device_id}:{conversation_id}"

    def _is_expired(self, session: Dict[str, Any], now: Optional[datetime.datetime] = None) -> bool:
        now = now or datetime.datetime.utcnow()
        last_ts = session.get("last_activity_at")
        if not isinstance(last_ts, datetime.datetime):
            return True
        return (now - last_ts).total_seconds() > self.inactivity_ttl

    def _load_memory_session(self, device_id: str, conversation_id: str) -> Optional[Dict[str, Any]]:
        key = self._session_key(device_id, conversation_id)
        # TODO (Valkey Migration): Read from Valkey first:
        # raw = cache_service._valkey_client.get(f"conv:{key}") if cache_service._valkey_client else None
        sess = self._memory_sessions.get(key)
        if sess is None:
            return None
        if self._is_expired(sess):
            self._memory_sessions.pop(key, None)
            logger.info(f"[ContextMemory] Session expired (> {self.inactivity_ttl}s): {key}")
            return None
        return copy.deepcopy(sess)

    def _save_memory_session(self, device_id: str, conversation_id: str, session_data: Dict[str, Any]) -> None:
        key = self._session_key(device_id, conversation_id)
        # Keep only the last max_turns exchanges (each turn = 2 messages: user + assistant)
        max_msgs = self.max_turns * 2
        msgs = session_data.get("messages", [])
        if len(msgs) > max_msgs:
            session_data["messages"] = msgs[-max_msgs:]
        self._memory_sessions[key] = session_data
        # TODO (Valkey Migration): Persist sliding session payload to Valkey with 1h TTL:
        # if cache_service._valkey_client is not None:
        #     cache_service._valkey_client.setex(f"conv:{key}", self.inactivity_ttl, json.dumps(session_data, default=str))

    async def _hydrate_from_db(
        self,
        db: AsyncSession,
        device_id: str,
        conversation_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Hydrate in-memory cache from PostgreSQL if active within the 1-hour window."""
        try:
            conv_res = await db.execute(
                select(Conversation).where(
                    Conversation.id == conversation_id,
                    Conversation.device_id == device_id,
                )
            )
            conv = conv_res.scalars().first()
            if not conv:
                return None

            now = datetime.datetime.utcnow()
            if (now - conv.last_activity_at).total_seconds() > self.inactivity_ttl:
                return None

            msg_res = await db.execute(
                select(ConversationMessage)
                .where(ConversationMessage.conversation_id == conversation_id)
                .order_by(desc(ConversationMessage.created_at), desc(ConversationMessage.id))
                .limit(self.max_turns * 2)
            )
            db_msgs = list(reversed(msg_res.scalars().all()))
            session_data = {
                "conversation_id": conversation_id,
                "device_id": device_id,
                "active_intent": conv.active_intent,
                "active_entities": dict(conv.active_entities or {}),
                "last_activity_at": conv.last_activity_at,
                "messages": [
                    {
                        "role": m.role,
                        "content_en": m.content_en,
                        "content_native": m.content_native,
                        "intent": m.intent,
                        "entities": m.entities or {},
                        "created_at": m.created_at.isoformat(),
                    }
                    for m in db_msgs
                ],
            }
            self._save_memory_session(device_id, conversation_id, session_data)
            return session_data
        except Exception as e:
            logger.warning(f"[ContextMemory] DB hydrate skipped ({e})")
            return None

    async def get_active_context(
        self,
        device_id: Optional[str],
        conversation_id: Optional[str],
        db: Optional[AsyncSession] = None,
        target_intent: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Return bounded active turns (last 4 turns within 1h TTL) and active entities."""
        dev_id = (device_id or "anonymous-device").strip()
        conv_id = resolve_conversation_id(dev_id, conversation_id)

        session = self._load_memory_session(dev_id, conv_id)
        if session is None and db is not None:
            session = await self._hydrate_from_db(db, dev_id, conv_id)

        if session is None:
            return {
                "conversation_id": conv_id,
                "device_id": dev_id,
                "active_intent": None,
                "active_entities": {},
                "history": [],
                "ttl_seconds_remaining": self.inactivity_ttl,
            }

        now = datetime.datetime.utcnow()
        elapsed = (now - session["last_activity_at"]).total_seconds()
        ttl_remaining = max(0, int(self.inactivity_ttl - elapsed))

        raw_msgs: List[Dict[str, Any]] = session.get("messages", [])
        active_entities = dict(session.get("active_entities") or {})
        prev_intent = session.get("active_intent")

        # Topic-shift filtering: prevent unrelated prior turns from polluting emergency or new domain
        filtered_msgs = raw_msgs
        if target_intent:
            norm_target = target_intent.strip().upper()
            if norm_target in HARD_RESET_INTENTS:
                filtered_msgs = []
                active_entities.pop("scheme", None)
                active_entities.pop("medicine", None)
            elif prev_intent and prev_intent != norm_target:
                if norm_target in SCHEME_INTENTS and prev_intent not in SCHEME_INTENTS:
                    filtered_msgs = [m for m in raw_msgs if m.get("intent") in SCHEME_INTENTS]
                elif norm_target == "MEDICINE_GENERIC_SEARCH" and prev_intent in SCHEME_INTENTS:
                    active_entities.pop("scheme", None)
                    filtered_msgs = [m for m in raw_msgs if m.get("intent") == "MEDICINE_GENERIC_SEARCH"]

        # Bound to last max_turns (4 turns = 8 messages) and max_chars budget
        bounded: List[Dict[str, str]] = []
        total_chars = 0
        for m in reversed(filtered_msgs[-(self.max_turns * 2) :]):
            txt = (m.get("content_en") or "").strip()
            if not txt:
                continue
            if total_chars + len(txt) > self.max_chars and bounded:
                break
            bounded.append({"role": m["role"], "content": txt})
            total_chars += len(txt)
        bounded.reverse()

        return {
            "conversation_id": conv_id,
            "device_id": dev_id,
            "active_intent": prev_intent,
            "active_entities": active_entities,
            "history": bounded,
            "ttl_seconds_remaining": ttl_remaining,
        }

    def contextualize_scheme_query(
        self,
        user_query: str,
        active_entities: Optional[Dict[str, Any]],
    ) -> Tuple[str, bool]:
        """Rewrite an entity-less follow-up scheme query using the active scheme in session."""
        if not active_entities or not active_entities.get("scheme"):
            return user_query, False

        active_scheme = str(active_entities["scheme"]).strip()
        q_lower = user_query.lower()

        # Check if user already named a scheme / acronym explicitly
        explicit_markers = [
            "pmjay", "pm-jay", "ayushman", "abha", "cghs", "esic", "rsby",
            "janani", "jssk", "matru", "rashtriya", "chiranjeevi", "karunya",
            "swasthya", "arogyasri", "aarogyasri", "biju", "niramaya", "nikshay",
        ]
        if any(m in q_lower for m in explicit_markers):
            return user_query, False

        # Also check if words of the active scheme name already appear in the query
        scheme_tokens = [t for t in re.findall(r"\w+", active_scheme.lower()) if len(t) > 3]
        if any(tok in q_lower for tok in scheme_tokens):
            return user_query, False

        rewritten = f"{active_scheme}: {user_query.strip()}"
        logger.info(f"[ContextMemory] Contextualized follow-up query -> '{rewritten}'")
        return rewritten, True

    async def append_turn(
        self,
        device_id: Optional[str],
        conversation_id: Optional[str],
        user_en: str,
        assistant_en: str,
        user_native: Optional[str] = None,
        assistant_native: Optional[str] = None,
        intent: Optional[str] = None,
        entity_updates: Optional[Dict[str, Any]] = None,
        db: Optional[AsyncSession] = None,
    ) -> str:
        """Append a user+assistant exchange to in-memory cache and best-effort PostgreSQL."""
        dev_id = (device_id or "anonymous-device").strip()
        conv_id = resolve_conversation_id(dev_id, conversation_id)
        now = datetime.datetime.utcnow()

        session = self._load_memory_session(dev_id, conv_id)
        if session is None:
            session = {
                "conversation_id": conv_id,
                "device_id": dev_id,
                "active_intent": intent,
                "active_entities": {},
                "last_activity_at": now,
                "messages": [],
            }

        prev_intent = session.get("active_intent")
        entities = dict(session.get("active_entities") or {})
        if intent and prev_intent and intent != prev_intent:
            if intent in HARD_RESET_INTENTS:
                entities.pop("scheme", None)
                entities.pop("medicine", None)
            elif intent in SCHEME_INTENTS and prev_intent not in SCHEME_INTENTS:
                entities.pop("medicine", None)
            elif intent not in SCHEME_INTENTS:
                entities.pop("scheme", None)

        if entity_updates:
            for k, v in entity_updates.items():
                if v:
                    entities[k] = v

        session["active_intent"] = intent or prev_intent
        session["active_entities"] = entities
        session["last_activity_at"] = now

        msgs = list(session.get("messages", []))
        if user_en and user_en.strip():
            msgs.append(
                {
                    "role": "user",
                    "content_en": user_en.strip(),
                    "content_native": (user_native or user_en).strip(),
                    "intent": intent,
                    "entities": entity_updates or {},
                    "created_at": now.isoformat(),
                }
            )
        if assistant_en and assistant_en.strip():
            msgs.append(
                {
                    "role": "assistant",
                    "content_en": assistant_en.strip(),
                    "content_native": (assistant_native or assistant_en).strip(),
                    "intent": intent,
                    "entities": entity_updates or {},
                    "created_at": now.isoformat(),
                }
            )

        session["messages"] = msgs[-(self.max_turns * 2) :]
        self._save_memory_session(dev_id, conv_id, session)

        # Best-effort PostgreSQL persistence
        if db is not None:
            try:
                stmt = pg_insert(Conversation).values(
                    id=conv_id,
                    device_id=dev_id,
                    active_intent=session["active_intent"],
                    active_entities=entities,
                    last_activity_at=now,
                    created_at=now,
                    updated_at=now,
                )
                stmt = stmt.on_conflict_do_update(
                    index_elements=["id"],
                    set_={
                        "active_intent": stmt.excluded.active_intent,
                        "active_entities": stmt.excluded.active_entities,
                        "last_activity_at": stmt.excluded.last_activity_at,
                        "updated_at": stmt.excluded.updated_at,
                    },
                )
                await db.execute(stmt)

                if user_en and user_en.strip():
                    db.add(
                        ConversationMessage(
                            conversation_id=conv_id,
                            device_id=dev_id,
                            role="user",
                            content_en=user_en.strip(),
                            content_native=(user_native or user_en).strip(),
                            intent=intent,
                            entities=entity_updates or {},
                            created_at=now,
                        )
                    )
                if assistant_en and assistant_en.strip():
                    db.add(
                        ConversationMessage(
                            conversation_id=conv_id,
                            device_id=dev_id,
                            role="assistant",
                            content_en=assistant_en.strip(),
                            content_native=(assistant_native or assistant_en).strip(),
                            intent=intent,
                            entities=entity_updates or {},
                            created_at=now,
                        )
                    )
                await db.commit()
            except Exception as e:
                await db.rollback()
                logger.warning(f"[ContextMemory] DB append skipped ({e})")

        return conv_id

    async def reset_conversation(
        self,
        device_id: Optional[str],
        conversation_id: Optional[str],
        db: Optional[AsyncSession] = None,
    ) -> str:
        dev_id = (device_id or "anonymous-device").strip()
        conv_id = resolve_conversation_id(dev_id, conversation_id)
        key = self._session_key(dev_id, conv_id)
        self._memory_sessions.pop(key, None)
        # TODO (Valkey Migration): cache_service._valkey_client.delete(f"conv:{key}")
        if db is not None:
            try:
                await db.execute(
                    delete(Conversation).where(
                        Conversation.id == conv_id,
                        Conversation.device_id == dev_id,
                    )
                )
                await db.commit()
            except Exception as e:
                await db.rollback()
                logger.warning(f"[ContextMemory] DB reset skipped ({e})")
        logger.info(f"[ContextMemory] Cleared session memory for {key}")
        return conv_id

    @staticmethod
    def format_context_injected(
        history: List[Dict[str, str]],
        current_user_query: Optional[str] = None,
    ) -> str:
        """Render the exact human-readable log/debug string for injected context."""
        lines = ["Context Injected -"]
        for msg in history:
            role_label = "User" if msg.get("role") == "user" else "Bot"
            lines.append(f"{role_label}: {msg.get('content', '').strip()}")
        if current_user_query is not None and current_user_query.strip():
            lines.append(f"User: {current_user_query.strip()}")
        return "\n".join(lines)


    async def list_active_sessions(self, db: Optional[AsyncSession] = None) -> List[Dict[str, Any]]:
        """List all non-expired active sessions from in-memory store (plus DB fallback if empty)."""
        now = datetime.datetime.utcnow()
        sessions_out: List[Dict[str, Any]] = []
        seen_keys = set()

        for key in list(self._memory_sessions.keys()):
            sess = self._memory_sessions.get(key)
            if not sess or self._is_expired(sess, now=now):
                continue
            elapsed = (now - sess["last_activity_at"]).total_seconds()
            ttl_rem = max(0, int(self.inactivity_ttl - elapsed))
            msgs = sess.get("messages", [])
            history_en = [{"role": m["role"], "content": m.get("content_en", "")} for m in msgs]
            sessions_out.append({
                "device_id": sess.get("device_id"),
                "conversation_id": sess.get("conversation_id"),
                "active_intent": sess.get("active_intent"),
                "active_entities": sess.get("active_entities") or {},
                "turns_used": len(msgs) // 2,
                "max_turns": self.max_turns,
                "ttl_seconds_remaining": ttl_rem,
                "last_activity_at": sess["last_activity_at"].isoformat() + "Z",
                "context_text": self.format_context_injected(history_en),
                "messages": msgs,
            })
            seen_keys.add((sess.get("device_id"), sess.get("conversation_id")))

        if db is not None:
            try:
                cutoff = now - datetime.timedelta(seconds=self.inactivity_ttl)
                convs = (
                    await db.execute(
                        select(Conversation)
                        .where(Conversation.last_activity_at >= cutoff)
                        .order_by(desc(Conversation.last_activity_at))
                        .limit(50)
                    )
                ).scalars().all()
                for c in convs:
                    if (c.device_id, c.id) in seen_keys:
                        continue
                    db_msgs = (
                        await db.execute(
                            select(ConversationMessage)
                            .where(ConversationMessage.conversation_id == c.id)
                            .order_by(desc(ConversationMessage.created_at), desc(ConversationMessage.id))
                            .limit(self.max_turns * 2)
                        )
                    ).scalars().all()
                    db_msgs = list(reversed(db_msgs))
                    msgs = [
                        {
                            "role": m.role,
                            "content_en": m.content_en,
                            "content_native": m.content_native,
                            "intent": m.intent,
                            "created_at": m.created_at.isoformat() + "Z",
                        }
                        for m in db_msgs
                    ]
                    elapsed = (now - c.last_activity_at).total_seconds()
                    ttl_rem = max(0, int(self.inactivity_ttl - elapsed))
                    history_en = [{"role": m["role"], "content": m["content_en"]} for m in msgs]
                    sessions_out.append({
                        "device_id": c.device_id,
                        "conversation_id": c.id,
                        "active_intent": c.active_intent,
                        "active_entities": dict(c.active_entities or {}),
                        "turns_used": len(msgs) // 2,
                        "max_turns": self.max_turns,
                        "ttl_seconds_remaining": ttl_rem,
                        "last_activity_at": c.last_activity_at.isoformat() + "Z",
                        "context_text": self.format_context_injected(history_en),
                        "messages": msgs,
                    })
            except Exception as e:
                logger.warning(f"[ContextMemory] DB list_active_sessions skipped ({e})")

        sessions_out.sort(key=lambda s: s["ttl_seconds_remaining"], reverse=True)
        return sessions_out

conversation_memory_service = ConversationMemoryService()
