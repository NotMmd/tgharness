"""Check actual artwork positions, including mixed-direction lines."""
from io import BytesIO
import json
import unittest
from importlib.util import find_spec

from tgharness.operations.preview import _render


def native():
    import ctypes
    try:
        ctypes.CDLL('libpangocairo-1.0.so.0')
    except OSError:
        return False
    return find_spec('PIL') is not None


@unittest.skipUnless(native(), 'needs preview and PangoCairo')
class LayoutPixels(unittest.IsolatedAsyncioTestCase):
    async def test_logical_order_is_not_screen_order(self):
        from PIL import Image
        parts = []
        for color in ('red', 'lime'):
            raw = BytesIO()
            Image.new('RGB', (48, 48), color).save(raw, format='WEBP', lossless=True)
            parts.append(raw.getvalue())
        blocks = [dict(kind='text', text=s, spans=[[2, 3, 1], [7, 8, 2]])
                  for s in ('A x to y ID-7', 'ب x و  y ID-7')]
        status, jpg = await _render([json.dumps(blocks).encode(), *parts], ['layout', ['still'] * 2, 3])
        self.assertEqual(status['warnings'], [])
        self.assertEqual(status['items'], [[], []])
        first, second, third, fourth = status['boxes']
        self.assertLess(first[0], second[0])
        self.assertGreater(third[0], fourth[0])
        self.assertGreater(third[1], first[1])
        with Image.open(BytesIO(jpg)) as image:
            for n, (x, y, side) in enumerate(status['boxes']):
                rgb = image.getpixel((x + side // 2, y + side // 2))
                self.assertGreater(rgb[n % 2], 220)
                self.assertLess(rgb[1 - n % 2], 50)

    async def test_white_art_visible_and_transparent_not_claimed(self):
        from PIL import Image, ImageDraw
        parts = []
        for visible in (True, False):
            buf = BytesIO()
            icon = Image.new('RGBA', (64, 64))
            if visible:
                ImageDraw.Draw(icon).ellipse((0, 0, 63, 63), fill='white')
            icon.save(buf, format='WEBP', lossless=True)
            parts.append(buf.getvalue())
        body = dict(kind='text', text='a b', spans=[[0, 1, 1], [2, 3, 2]])
        status, jpg = await _render([json.dumps([body]).encode(), *parts], ['layout', ['still'] * 2, 3])
        x, y, side = status['boxes'][0]
        with Image.open(BytesIO(jpg)) as image:
            gray = image.crop((x, y, x+side, y+side)).convert('L')
            self.assertLess(gray.getextrema()[0], 180)
            self.assertGreater(gray.getpixel((side//2, side//2)), 230)
        self.assertEqual(status['items'][1], 'NO_PREVIEW')

    async def test_long_message_marks_clipped_slots_but_keeps_two_menu_rows(self):
        from PIL import Image
        body = dict(kind='text', text='ب\n' * 100 + 'x', spans=[[200, 201, 0]])
        rows = [dict(kind='reply_button', text='□ تست', row=i, spans=[[0, 1, 0]]) for i in (1, 2)]
        status, jpg = await _render([json.dumps([body, *rows]).encode()], ['layout', [], 3])
        self.assertIn('clipped', status['warnings'])
        off, first, second = status['boxes']
        self.assertIsNone(off)
        self.assertLess(first[1], second[1])
        with Image.open(BytesIO(jpg)) as image:
            self.assertLessEqual(image.height, 1800)

    async def test_link_style_not_markup_or_target_and_missing_markers(self):
        from PIL import Image
        blocks = [dict(kind='text', text='<b>Buy</b> *', styles=[[3, 6, 'link']], spans=[[11, 12, 1]])]
        status, jpg = await _render([json.dumps(blocks).encode(), b''], ['layout', ['missing'], 3])
        self.assertEqual(status['items'], ['NO_PREVIEW'])
        with Image.open(BytesIO(jpg)) as im:
            x, y, side = status['boxes'][0]
            box = im.crop((x, y, x + side, y + side))
            self.assertLess(box.convert('L').getextrema()[0], 150)
            self.assertTrue(any(b > 140 and b > r + 100 for r, g, b in im.crop((48, 38, x, y+side)).get_flattened_data()))


class MessagePlan(unittest.TestCase):
    def test_fork_astral_text_keeps_tail_and_repeated_emoji_pages(self):
        from pyrogram.types.messages_and_media.message import Str
        from tgharness.operations.message_layout import Plan
        plan = Plan(2)
        text = Str('👋' * 7 + 'z' * 4089)
        plan.body('text', text, [dict(type='custom_emoji', custom_emoji_id=str(i+1), offset=i*2, length=2)
                                for i in range(7)])
        self.assertEqual(plan.blocks[0]['text'], str(text))
        self.assertEqual(plan.blocks[0]['spans'][-1], [6, 7, 1])
        self.assertEqual(plan.items[0]['emoji_id'], '7')
        self.assertEqual(plan.warnings, {'other_emoji_pages'})

    def test_no_action_fields_and_exact_utf16_repeated_slots(self):
        from tgharness.operations import message_layout
        from pyrogram import types, enums
        kind = enums.MessageEntityType
        msg = types.Message(id=7, text='🌟 خرید 👋 / 👋', entities=[
            types.MessageEntity(type=kind.TEXT_LINK, offset=3, length=4, url='PRIVATE_TARGET'),
            types.MessageEntity(type=kind.CUSTOM_EMOJI, offset=8, length=2, custom_emoji_id='71'),
            types.MessageEntity(type=kind.CUSTOM_EMOJI, offset=13, length=2, custom_emoji_id='72')],
            reply_markup=types.ReplyKeyboardMarkup([['بازگشت', 'Help']]))
        plan = message_layout.prepare(msg, 1)
        self.assertNotIn('PRIVATE_TARGET', json.dumps(plan.blocks))
        self.assertEqual(plan.blocks[0]['spans'], [[7, 8, 1], [11, 12, 2]])
        self.assertEqual([i['emoji_id'] for i in plan.items], ['71', '72'])
        self.assertEqual([b['text'] for b in plan.blocks[1:]], ['بازگشت', 'Help'])
        self.assertEqual([b['column'] for b in plan.blocks[1:]], [1, 2])
        self.assertEqual(plan.blocks[0]['styles'], [[2, 6, 'link']])
    def test_rich_emoji_not_matched_by_fallback_and_quote_independent(self):
        from types import SimpleNamespace as NS
        from pyrogram import types, enums
        from pyrogram.raw import types as r
        from tgharness.operations import message_layout
        body = r.RichMessage(blocks=[r.PageBlockParagraph(text=r.TextConcat(texts=[
            r.TextPlain(text='👋 '), r.TextCustomEmoji(document_id=15, alt='👋'),
            r.TextBold(text=r.TextCustomEmoji(document_id=16, alt='👋'))]))], photos=[], documents=[])
        quote = NS(text='👋', entities=[types.MessageEntity(type=enums.MessageEntityType.CUSTOM_EMOJI,
                                                           offset=0, length=2, custom_emoji_id='15')])
        msg = NS(id=1, _raw=NS(rich_message=body), quote=quote)
        plan = message_layout.prepare(msg, 1)
        self.assertEqual([b['kind'] for b in plan.blocks], ['quote', 'rich'])
        self.assertEqual(plan.blocks[1]['spans'], [[2, 3, 1], [3, 4, 2]])
        self.assertEqual(plan.items[0]['count'], 2)
        self.assertEqual(plan.items[1]['occurrences'][0]['offset'], 5)

    def test_rich_spoilers_do_not_reach_worker(self):
        from types import SimpleNamespace as NS
        from pyrogram.raw import types as r
        from tgharness.operations import message_layout
        from tgharness.core.errors import HarnessError
        body = r.RichMessage(blocks=[r.PageBlockParagraph(text=r.TextSpoiler(
            text=r.TextPlain(text='secret')))], photos=[], documents=[])
        with self.assertRaises(HarnessError):
            message_layout.prepare(NS(id=1, _raw=NS(rich_message=body)), 1)
