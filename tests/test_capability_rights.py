import json
import unittest
from io import BytesIO
from unittest.mock import AsyncMock, call

from pyrogram import enums, raw, types
from pyrogram.raw.core import TLObject

from tgharness.operations import permissions


r = raw.types
CHAT = -1001234567890


def parsed(participant):
    def wire(obj):
        return TLObject.read(BytesIO(obj.write()))

    users = {uid: wire(r.User(id=uid, first_name="PRIVATE", phone="PRIVATE", access_hash=43211234))
             for uid in (7, 8)}
    return types.ChatMember._parse(None, wire(participant), users, {})


class CapabilityRights(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = AsyncMock()
        self.app.get_me.return_value = types.User(id=7, phone_number="PRIVATE")

    async def evidence(self, chat, member=None):
        self.app.reset_mock()
        self.app.get_chat.return_value = chat
        self.app.get_chat_member.return_value = member
        data = await permissions.capability_evidence(self.app, chat.id)
        expected = [call.get_chat(chat.id, force_full=False), call.get_me()]
        if member is not None:
            expected.append(call.get_chat_member(chat.id, 7))
        self.assertEqual(self.app.mock_calls, expected)
        self.assertEqual((data["chat_id"], data["chat_type"], data["user_id"]),
                         (str(chat.id), chat.type.name.lower(), "7"))
        self.assertNotIn("PRIVATE", json.dumps(data))
        self.assertNotIn("43211234", json.dumps(data))
        self.assertEqual(set(data["telegram"]), {"read", "send", "pin", "delete", "download", "manage_members"})
        for entry in (*data["telegram"].values(), *data["runtime"].values()):
            self.assertEqual(set(entry), {"status", "reason"})
            self.assertIn(entry["status"], ("allowed", "denied", "unknown"))
            self.assertRegex(entry["reason"], r"^[a-z]+(?:_[a-z]+)*$")
        return data

    def statuses(self, data, **expected):
        self.assertEqual({key: data["telegram"][key]["status"] for key in expected}, expected)

    async def test_private_profile_does_not_prove_access(self):
        for kind in (enums.ChatType.PRIVATE, enums.ChatType.BOT):
            chat = types.Chat(id=42, type=kind, bio="PRIVATE", invite_link="PRIVATE")
            data = await self.evidence(chat)
            self.assertEqual(set(data), {"chat_id", "user_id", "chat_type", "telegram", "runtime"})
            self.assertEqual(data["runtime"], {})
            self.statuses(data, read="unknown", send="unknown", pin="unknown", delete="unknown",
                          download="unknown", manage_members="denied")

    async def test_member_defaults_and_own_delete_are_independent(self):
        member = parsed(r.ChannelParticipant(user_id=7, date=1))
        chat = types.Chat(id=CHAT, type=enums.ChatType.SUPERGROUP, title="PRIVATE",
                          permissions=types.ChatPermissions(can_send_messages=False, can_pin_messages=True),
                          has_protected_content=False, has_visible_history=False)
        data = await self.evidence(chat, member)
        self.assertEqual(data["role"], "member")
        self.statuses(data, read="allowed", send="denied", pin="allowed", delete="allowed",
                      download="allowed", manage_members="denied")
        chat.permissions = None
        chat.has_protected_content = None
        self.statuses(await self.evidence(chat, member), send="unknown", pin="unknown", download="unknown")
        chat.has_protected_content = True
        self.statuses(await self.evidence(chat, member), read="allowed", download="denied")

    async def test_mismatched_peer_account_or_participant_fails(self):
        from tgharness.core.errors import HarnessError

        self.app.get_chat.return_value = types.Chat(id=CHAT, type=enums.ChatType.SUPERGROUP)
        self.app.get_chat_member.return_value = parsed(r.ChannelParticipant(user_id=8, date=1))
        for ref in (CHAT + 1, "me", "self", CHAT):
            with self.assertRaises(HarnessError) as error:
                await permissions.capability_evidence(self.app, ref)
            self.assertEqual(error.exception.code, "TARGET_MISMATCH")
        self.app.get_chat_member.assert_awaited_once_with(CHAT, 7)
        self.app.get_me.return_value = types.User(id=None)
        with self.assertRaises(HarnessError):
            await permissions.capability_evidence(self.app, CHAT)
        self.app.get_chat_member.assert_awaited_once_with(CHAT, 7)

    async def test_restrictions_require_membership_and_preserve_missing_flags(self):
        chat = types.Chat(id=CHAT, type=enums.ChatType.SUPERGROUP,
                          permissions=types.ChatPermissions(can_send_messages=True, can_pin_messages=True))
        member = parsed(r.ChannelParticipantBanned(peer=r.PeerUser(user_id=7), kicked_by=8, date=1,
                        banned_rights=r.ChatBannedRights(until_date=0, send_messages=True, pin_messages=True)))
        self.statuses(await self.evidence(chat, member), read="allowed", send="denied", pin="denied",
                      manage_members="denied", delete="allowed")
        member.permissions = types.ChatPermissions()
        self.statuses(await self.evidence(chat, member), send="unknown", pin="unknown")
        member.permissions = types.ChatPermissions(can_send_messages=True, can_pin_messages=True)
        for member.is_member in (None, False):
            self.statuses(await self.evidence(chat, member), read="unknown", send="unknown", pin="unknown")

    async def test_channel_posts_and_pins_use_distinct_admin_rights(self):
        chat = types.Chat(id=CHAT, type=enums.ChatType.CHANNEL,
                          permissions=types.ChatPermissions(can_send_messages=True, can_pin_messages=True))
        subscriber = parsed(r.ChannelParticipant(user_id=7, date=1))
        self.statuses(await self.evidence(chat, subscriber), read="allowed", send="denied", pin="denied",
                      manage_members="denied", delete="unknown")
        admin = parsed(r.ChannelParticipantAdmin(user_id=7, promoted_by=8, date=1, rank="PRIVATE",
                       admin_rights=r.ChatAdminRights(post_messages=True, pin_messages=True, ban_users=True)))
        self.statuses(await self.evidence(chat, admin), send="allowed", pin="denied", manage_members="allowed")
        admin.privileges = types.ChatPrivileges(can_edit_messages=True, can_delete_messages=True)
        self.statuses(await self.evidence(chat, admin), send="denied", pin="allowed", delete="allowed",
                      manage_members="denied")
        admin.privileges = None
        self.statuses(await self.evidence(chat, admin), send="unknown", pin="unknown", manage_members="unknown")
        owner = parsed(r.ChannelParticipantCreator(user_id=7, admin_rights=r.ChatAdminRights()))
        self.statuses(await self.evidence(chat, owner), read="allowed", send="allowed", pin="allowed",
                      delete="allowed", manage_members="allowed", download="unknown")

    async def test_group_admin_can_send_but_needs_specific_flags(self):
        chat = types.Chat(id=-47, type=enums.ChatType.GROUP,
                          permissions=types.ChatPermissions(can_send_messages=False, can_pin_messages=True))
        admin = parsed(r.ChatParticipantAdmin(user_id=7, inviter_id=8, date=1))
        self.statuses(await self.evidence(chat, admin), read="allowed", send="allowed", pin="unknown",
                      delete="allowed", manage_members="unknown")
        admin.privileges = types.ChatPrivileges(can_pin_messages=True, can_delete_messages=False,
                                                can_promote_members=True, can_restrict_members=False)
        self.statuses(await self.evidence(chat, admin), pin="allowed", delete="allowed", manage_members="denied")
        owner = parsed(r.ChatParticipantCreator(user_id=7))
        self.statuses(await self.evidence(chat, owner), pin="allowed", manage_members="allowed")

    async def test_nonparticipant_and_missing_membership_are_not_bans(self):
        from pyrogram.errors import ChatAdminRequired, FloodWait, UserNotParticipant

        chat = types.Chat(id=CHAT, type=enums.ChatType.SUPERGROUP, is_public=True, has_protected_content=False)
        left = parsed(r.ChannelParticipantLeft(peer=r.PeerUser(user_id=7)))
        self.statuses(await self.evidence(chat, left), read="unknown", send="unknown", download="unknown",
                      manage_members="denied")
        for error in (UserNotParticipant, ChatAdminRequired):
            self.app.get_chat_member.side_effect = error
            data = await self.evidence(chat, left)
            self.assertNotIn("role", data)
            self.statuses(data, read="unknown", send="unknown", download="unknown")
        self.app.get_chat_member.side_effect = FloodWait(7)
        with self.assertRaises(FloodWait):
            await permissions.capability_evidence(self.app, CHAT)

    async def test_explicit_view_ban_and_unverified_membership(self):
        chat = types.Chat(id=CHAT, type=enums.ChatType.SUPERGROUP, has_protected_content=False)
        banned = parsed(r.ChannelParticipantBanned(peer=r.PeerUser(user_id=7), kicked_by=8, date=1,
                        banned_rights=r.ChatBannedRights(until_date=0, view_messages=True)))
        self.statuses(await self.evidence(chat, banned), read="denied", send="denied", pin="denied",
                      manage_members="denied", download="denied")
        member = parsed(r.ChannelParticipant(user_id=7, date=1))
        member.is_member = False
        self.statuses(await self.evidence(chat, member), read="unknown", delete="unknown", download="unknown")
        member.status = None
        data = await self.evidence(chat, member)
        self.assertNotIn("role", data)
        self.statuses(data, read="unknown", manage_members="unknown")

    async def test_slow_mode_setting_is_not_a_current_cooldown(self):
        from datetime import datetime, timedelta, timezone

        member = parsed(r.ChannelParticipant(user_id=7, date=1))
        chat = types.Chat(id=CHAT, type=enums.ChatType.SUPERGROUP, slow_mode_delay=60,
                          permissions=types.ChatPermissions(can_send_messages=True))
        now = datetime.now(timezone.utc)
        for chat.slowmode_next_send_date in (None, now - timedelta(minutes=1)):
            data = await self.evidence(chat, member)
            self.statuses(data, send="allowed")
            self.assertEqual(data["runtime"], {})
        chat.slowmode_next_send_date = now + timedelta(minutes=1)
        data = await self.evidence(chat, member)
        self.statuses(data, send="allowed")
        self.assertEqual(data["runtime"], {"send": {"status": "denied", "reason": "slow_mode"}})

    async def test_plain_text_restriction_hidden_by_fork_projection(self):
        def channel(**kwargs):
            raw_chat = r.Channel(id=1234567890, title="PRIVATE", date=1, megagroup=True,
                                 photo=r.ChatPhotoEmpty(), **kwargs)
            return types.Chat._parse_chat(None, TLObject.read(BytesIO(raw_chat.write())))

        ban = r.ChatBannedRights(until_date=0, send_plain=True)
        chat = channel(default_banned_rights=ban)
        member = parsed(r.ChannelParticipant(user_id=7, date=1))
        self.assertIs(chat.permissions.can_send_messages, True)
        self.statuses(await self.evidence(chat, member), send="denied", pin="allowed")
        restricted = parsed(r.ChannelParticipantBanned(peer=r.PeerUser(user_id=7), kicked_by=8, date=1,
                                                      banned_rights=ban))
        self.assertIs(restricted.permissions.can_send_messages, True)
        self.statuses(await self.evidence(channel(banned_rights=ban), restricted), send="denied")
        self.statuses(await self.evidence(channel(), restricted), send="unknown")

    async def test_forbidden_chat_does_not_require_member_lookup(self):
        chat = types.Chat(id=CHAT, type=enums.ChatType.CHANNEL, is_banned=True)
        self.statuses(await self.evidence(chat), read="denied", send="denied", download="denied")

    async def test_bot_session_cannot_read_history_and_paid_send_needs_more_evidence(self):
        chat = types.Chat(id=CHAT, type=enums.ChatType.SUPERGROUP, paid_message_star_count=5,
                          permissions=types.ChatPermissions(can_send_messages=True))
        member = parsed(r.ChannelParticipant(user_id=7, date=1))
        self.statuses(await self.evidence(chat, member), read="allowed", send="unknown")
        self.app.get_me.return_value.is_bot = True
        self.statuses(await self.evidence(chat, member), read="denied", download="unknown")

    async def test_unsupported_chats_and_content_restrictions_are_not_grants(self):
        member = parsed(r.ChannelParticipant(user_id=7, date=1))
        chat = types.Chat(id=CHAT, type=enums.ChatType.SUPERGROUP, is_restricted=True,
                          permissions=types.ChatPermissions(can_send_messages=True), has_protected_content=False)
        self.statuses(await self.evidence(chat, member), read="unknown", download="unknown", send="unknown")
        chat.type = None
        data = await permissions.capability_evidence(self.app, CHAT)
        self.assertEqual(data["chat_type"], "unknown")
        self.statuses(data, read="unknown", send="unknown", manage_members="unknown")
        self.app.get_chat_member.assert_awaited_once()

    async def test_handle_matches_primary_or_active_alias_before_membership(self):
        from tgharness.core.errors import HarnessError

        chat = types.Chat(id=CHAT, type=enums.ChatType.SUPERGROUP, username="primary",
                          active_usernames=[types.Username(username="alias", is_active=True)])
        self.app.get_chat.return_value = chat
        self.app.get_chat_member.return_value = parsed(r.ChannelParticipant(user_id=7, date=1))
        with self.assertRaises(HarnessError) as error:
            await permissions.capability_evidence(self.app, "@another")
        self.assertEqual(error.exception.code, "TARGET_MISMATCH")
        self.app.get_chat_member.assert_not_awaited()
        for ref in ("@Primary", "@Alias"):
            data = await permissions.capability_evidence(self.app, ref)
            self.assertEqual(data["chat_id"], str(CHAT))

    async def test_paid_group_does_not_remove_owner_rights(self):
        chat = types.Chat(id=CHAT, type=enums.ChatType.SUPERGROUP, paid_message_star_count=1)
        owner = parsed(r.ChannelParticipantCreator(user_id=7, admin_rights=r.ChatAdminRights()))
        self.statuses(await self.evidence(chat, owner), send="allowed")
