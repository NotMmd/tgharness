"""Custom emoji selections from real, offline PyroTGFork messages."""
import unittest
from io import BytesIO
from unittest.mock import Mock

from pyrogram import types
from pyrogram.raw import types as r
from pyrogram.raw.core import TLObject

from tgharness.operations.emoji import occurrences

EID = 9007199254740993


def decode(obj):
    return TLObject.read(BytesIO(obj.write()))


async def parse(message="", **fields):
    wire = r.Message(id=4, peer_id=r.PeerUser(user_id=55), date=1735819200, message=message, **fields)
    user = decode(r.User(id=55, first_name="Menu", bot=True, bot_info_version=1))
    return await types.Message._parse(Mock(message_cache={}), decode(wire), users={55: user}, chats={}, replies=0)


class EmojiSources(unittest.IsolatedAsyncioTestCase):
    async def test_quoted_custom_emoji_has_its_own_utf16_offsets(self):
        quote = r.MessageReplyHeader(reply_to_msg_id=3, quote_text='🌱 👋', quote_offset=11,
                                     quote_entities=[r.MessageEntityCustomEmoji(offset=3, length=2, document_id=EID)])
        msg = await parse('رد شد', reply_to=quote)
        self.assertEqual(occurrences(msg), [dict(id=str(EID), source='quote', offset=3, length=2, fallback='👋')])

    async def test_inline_bot_menu_preserves_positions_not_actions(self):
        icon = r.KeyboardButtonStyle(icon=EID)
        markup = r.ReplyInlineMarkup(rows=[
            r.KeyboardButtonRow(buttons=[
                r.KeyboardButtonCallback(text="No icon", data=b"hidden"),
                r.KeyboardButtonCallback(text="Next", style=icon, data=b"secret"),
            ]),
            r.KeyboardButtonRow(buttons=[
                r.KeyboardButtonUrl(text="Open", style=icon, url="https://example.org/private"),
            ]),
        ])
        msg = await parse("Menu", reply_markup=markup)
        self.assertIsInstance(msg.reply_markup, types.InlineKeyboardMarkup)
        expected = [dict(id=str(EID), source="inline_button", row=1, column=2, label="Next"),
                    dict(id=str(EID), source="inline_button", row=2, column=1, label="Open")]
        self.assertEqual(occurrences(msg), expected)
        self.assertEqual(occurrences(types.Message(id=4, reply_markup=msg.reply_markup)), expected)

    async def test_persistent_reply_keyboard_uses_only_bounded_visible_text(self):
        markup = r.ReplyKeyboardMarkup(persistent=True, rows=[r.KeyboardButtonRow(buttons=[
            r.KeyboardButton(text="Plain"),
            r.KeyboardButtonSimpleWebView(text="📚" * 100, url="https://example.org/private",
                                          style=r.KeyboardButtonStyle(icon=EID)),
        ])])
        msg = await parse("Menu", reply_markup=markup)
        self.assertIsInstance(msg.reply_markup, types.ReplyKeyboardMarkup)
        expected = [dict(id=str(EID), source="reply_button", row=1, column=2, label="📚" * 64)]
        self.assertEqual(occurrences(msg), expected)
        self.assertEqual(occurrences(types.Message(id=4, reply_markup=msg.reply_markup)), expected)

    async def test_wire_icons_survive_incomplete_parsing_without_duplicates(self):
        for cls, source in ((r.ReplyInlineMarkup, "inline_button"), (r.ReplyKeyboardMarkup, "reply_button")):
            with self.subTest(source=source):
                button = r.KeyboardButton(text="Repeat", style=r.KeyboardButtonStyle(icon=EID))
                msg = await parse(reply_markup=cls(rows=[r.KeyboardButtonRow(buttons=[button, button])]))
                keyboard = msg.reply_markup.inline_keyboard if cls is r.ReplyInlineMarkup else msg.reply_markup.keyboard
                keyboard[0][0].icon_custom_emoji_id = None
                expected = [dict(id=str(EID), source=source, row=1, column=i, label="Repeat") for i in (1, 2)]
                self.assertEqual(occurrences(msg), expected)
                self.assertEqual(occurrences(msg._raw), expected)

    def test_button_ids_are_strict_and_lossless(self):
        ids = (True, 0, -5, 1.5, "01", "٢", "abc", str(2**63), EID)
        buttons = [types.InlineKeyboardButton("Icon", icon_custom_emoji_id=i) for i in ids]
        msg = types.Message(id=1, reply_markup=types.InlineKeyboardMarkup([buttons]))
        self.assertEqual(occurrences(msg), [dict(id=str(EID), source="inline_button", row=1,
                                                 column=len(ids), label="Icon")])

    async def test_utf16_in_body_or_caption_uses_each_span_once(self):
        photo = r.Photo(id=5, access_hash=6, file_reference=b"", date=1735819200, dc_id=2,
                        sizes=[r.PhotoSize(type="m", w=320, h=200, size=256)])
        preview = r.MessageMediaWebPage(webpage=r.WebPageEmpty(id=22))
        for source, media in (("text", None), ("text", preview),
                              ("caption", r.MessageMediaPhoto(photo=photo)), ("caption", r.MessageMediaEmpty())):
            with self.subTest(source=source):
                entities = [r.MessageEntityCustomEmoji(offset=i, length=2, document_id=EID) for i in (3, 5)]
                msg = await parse("🌱 👋👋", entities=entities, media=media)
                self.assertEqual(getattr(msg, source), "🌱 👋👋")
                expected = [dict(id=str(EID), source=source, offset=i, length=2, fallback="👋") for i in (3, 5)]
                self.assertEqual(occurrences(msg), expected)
                self.assertEqual(occurrences(msg._raw), expected)
                msg.entities = msg.caption_entities = None
                self.assertEqual(occurrences(msg), expected)

    def test_bad_spans_or_unrelated_entities_do_not_authorize_documents(self):
        from pyrogram.enums import MessageEntityType as Kind

        entities = [types.MessageEntity(type=Kind.CUSTOM_EMOJI, offset=i, length=n, custom_emoji_id=str(EID))
                    for i, n in ((-1, 2), (1, 1), (0, 3), (0, 0), (False, 2))]
        entities.append(types.MessageEntity(type=Kind.BOLD, offset=0, length=2, custom_emoji_id="123"))
        entities.append(types.MessageEntity(type=Kind.CUSTOM_EMOJI, offset=0, length=2, custom_emoji_id=EID))
        msg = types.Message(id=1, caption="👋", caption_entities=entities)
        self.assertEqual(occurrences(msg), [dict(id=str(EID), source="caption", offset=0, length=2, fallback="👋")])

    async def test_rich_repeats_ignore_images_invalid_ids_and_hidden_targets(self):
        emoji = r.TextCustomEmoji(document_id=EID, alt="🌱")
        body = r.RichMessage(photos=[], documents=[r.DocumentEmpty(id=44)], blocks=[
            r.PageBlockParagraph(text=r.TextConcat(texts=[
                r.TextUrl(text=emoji, url="https://example.org/private", webpage_id=77),
                r.TextImage(document_id=33, w=1, h=1), r.TextCustomEmoji(document_id=-8, alt="bad"),
                r.TextBold(text=emoji),
            ])),
        ])
        msg = await parse(rich_message=body)
        expected = [dict(id=str(EID), source="rich", fallback="🌱")] * 2
        self.assertEqual(occurrences(msg), expected)
        self.assertEqual(occurrences(msg._raw), expected)

    async def test_reaction_counts_do_not_duplicate_or_suppress_other_sources(self):
        reactions = r.MessageReactions(results=[
            r.ReactionCount(reaction=r.ReactionEmoji(emoticon="👍"), count=3),
            r.ReactionCount(reaction=r.ReactionCustomEmoji(document_id=EID), count=7, chosen_order=0),
            r.ReactionCount(reaction=r.ReactionPaid(), count=1),
        ])
        msg = await parse("👋", entities=[r.MessageEntityCustomEmoji(offset=0, length=2, document_id=EID)],
                          reactions=reactions)
        expected = [dict(id=str(EID), source="text", offset=0, length=2, fallback="👋"),
                    dict(id=str(EID), source="reaction")]
        self.assertEqual(occurrences(msg), expected)
        self.assertEqual(occurrences(msg._raw), expected)
        msg.reactions = None
        self.assertEqual(occurrences(msg), expected)

    def test_parsed_only_reactions_ignore_missing_types_and_invalid_ids(self):
        counts = [types.Reaction(type=types.ReactionTypeCustomEmoji(custom_emoji_id=i), count=2)
                  for i in (0, "03", EID)]
        msg = types.Message(id=2, reactions=types.MessageReactions(reactions=[types.Reaction(), *counts]))
        self.assertEqual(occurrences(msg), [dict(id=str(EID), source="reaction")])

    def test_missing_label_never_falls_back_to_a_button_action(self):
        button = types.KeyboardButton("Menu", icon_custom_emoji_id=str(EID),
                                      web_app=types.WebAppInfo(url="https://example.org/private"))
        button.text = None
        msg = types.Message(id=2, reply_markup=types.ReplyKeyboardMarkup([["Plain", button]]))
        self.assertEqual(occurrences(msg), [dict(id=str(EID), source="reply_button", row=1, column=2, label="")])
