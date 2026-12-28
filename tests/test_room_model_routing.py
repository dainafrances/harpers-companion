import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("OPENROUTER_API_KEY", "fictional-key")
from src import router

PRIMARY = "example/primary"
ALTERNATE = "google/gemma-4-26b-a4b-it"
ROUTES = {"101:201": ALTERNATE, "102:202": ALTERNATE}
PRIVATE_ROUTES = {"101:201": "cabin", "102:202": "harpers"}


def completion(text):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=[], annotations=[]))])


class RoomModelTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_pairs_only(self):
        with patch.dict(os.environ, {"MODEL_ROOM_OVERRIDES": json.dumps(ROUTES)}):
            for guild, channel in ((101,201), (102,202)):
                self.assertEqual(router.room_reply_model(primary_model=PRIMARY, guild_id=guild, channel_id=channel), ALTERNATE)
            for guild, channel in ((101,202), (103,201), (102,203), (None,201), (101,None)):
                self.assertEqual(router.room_reply_model(primary_model=PRIMARY, guild_id=guild, channel_id=channel), PRIMARY)
        for invalid in ('bad', '[]', '{"101:201":"google/gemma-4-26b-a4b-it","bad":"x/y"}'):
            with patch.dict(os.environ, {"MODEL_ROOM_OVERRIDES": invalid}):
                self.assertEqual(router.room_reply_model(primary_model=PRIMARY, guild_id=101, channel_id=201), PRIMARY)

    def test_private_review_requires_exact_route_and_matching_trusted_zone(self):
        with patch.dict(os.environ, {"PRIVATE_REVIEW_ROOM_ROUTES": json.dumps(PRIVATE_ROUTES)}):
            for guild, channel, zone, expected in ((101,201,"cabin","cabin"), (102,202,"harpers","harpers"), (101,202,"cabin",None), (101,201,"harpers",None), (101,203,"cabin",None), (None,201,"cabin",None)):
                self.assertEqual(router._configured_private_review_zone(guild_id=guild, channel_id=channel, trusted_zone=zone), expected)
        with patch.dict(os.environ, {"PRIVATE_REVIEW_ROOM_ROUTES": '{"101:201":"cabin","bad":"harpers"}'}):
            self.assertIsNone(router._configured_private_review_zone(guild_id=101, channel_id=201, trusted_zone="cabin"))

    async def test_context_preserved_and_auditor_not_switched(self):
        audit = lambda decision: completion(json.dumps({"decision": decision, "reason_codes": ["EXPLICIT_CONFIDENCE"] if decision == "REJECT" else []}))
        create = AsyncMock(side_effect=[completion("Draft"), audit("REJECT"), completion("Safe reply"), audit("ALLOW")])
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        with patch.dict(os.environ, {"MODEL_PRIMARY": PRIMARY, "MODEL_ROOM_OVERRIDES": json.dumps(ROUTES), "PRIVATE_REVIEW_ROOM_ROUTES": json.dumps(PRIVATE_ROUTES), "PRIVACY_AUDIT_MODEL": ""}), patch.object(router, "_client", client), patch.object(router, "build_system_prompt", return_value="IDENTITY"):
            response = await router.generate_companion_reply(user_text="Hello", history=[], latest_journal="A fictional journal", is_dm=False, speaker_name="Daina", speaker_is_owner=True, continuity_writer_context="Fictional silver kite", continuity_auditor_context="Fictional confidentiality evidence", discord_guild_id=101, discord_channel_id=201, discord_continuity_zone="cabin")
        self.assertEqual(response.reply_text, "Safe reply")
        for call in (create.await_args_list[1], create.await_args_list[3]):
            prompt = call.kwargs["messages"][0]["content"]
            self.assertIn(router.PRIVACY_AUDITOR_SYSTEM, prompt)
            self.assertIn("The Cabin is a private group", prompt)
            self.assertIn("Keep every existing confidentiality", prompt)
            self.assertIn("not evidence that a specific confidence was disclosed", prompt)
            self.assertIn("Retain all existing rejection criteria", prompt)
        self.assertEqual(router._private_room_audit_system("nest"), router.PRIVACY_AUDITOR_SYSTEM)
        self.assertEqual(router._private_room_audit_system(None), router.PRIVACY_AUDITOR_SYSTEM)
        self.assertIn("The Harpers is private", router._private_room_audit_system("harpers"))
        self.assertEqual([call.kwargs['model'] for call in create.await_args_list], [ALTERNATE, PRIMARY, ALTERNATE, PRIMARY])
        self.assertIn("Fictional silver kite", str(create.await_args_list[0].kwargs['messages']))
        self.assertNotIn("Fictional silver kite", str(create.await_args_list[2].kwargs['messages']))
        for call in (create.await_args_list[0], create.await_args_list[2]):
            self.assertEqual(call.kwargs['extra_body']['provider']['data_collection'], 'deny')
            self.assertTrue(call.kwargs['extra_body']['provider']['zdr'])

    async def test_override_without_imported_events_still_uses_primary_auditor(self):
        create = AsyncMock(side_effect=[completion("Hello"), completion(json.dumps({"decision": "ALLOW", "reason_codes": []}))])
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        with patch.dict(os.environ, {"MODEL_PRIMARY": PRIMARY, "MODEL_ROOM_OVERRIDES": json.dumps(ROUTES)}), patch.object(router, "_client", client), patch.object(router, "build_system_prompt", return_value="IDENTITY"):
            await router.generate_companion_reply(user_text="Hello", history=[], latest_journal=None, is_dm=False, speaker_name="Daina", speaker_is_owner=True, discord_guild_id=101, discord_channel_id=201)
        self.assertEqual([call.kwargs['model'] for call in create.await_args_list], [ALTERNATE, PRIMARY])
        self.assertIn("No imported continuity events", str(create.await_args_list[1].kwargs['messages']))
