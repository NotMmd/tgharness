"""See the assets in a message, not merely Unicode fallbacks or file names."""
import base64
from io import BytesIO
import json
from pathlib import Path
import unittest

from .base import OfflineCase
from . import test_mcp_stdio as wire
from .test_frames import TGS, VIDEO, movie, sticker
from .test_preview import ACC, CHAT, PILLOW


@unittest.skipUnless(PILLOW, 'install preview extra')
class EmojiVision(OfflineCase):
    def setUp(self):
        super().setUp()
        from PIL import Image
        self.configure()
        Image.new('RGBA', (64, 64), 'lime').save(self.home / 'emoji.webp', lossless=True)

    def test_rejects_other_media_and_unknown_pages_before_streaming(self):
        self.start_server()
        self.invoke(*ACC, 'limits-set', '--read', '120', '--burst', '12')
        for flags in [('--emojis', '--album'), ('--emojis', '--emoji-id', '91'), ('--emoji-page', '1'),
                      ('--emojis', '--emoji-page', '0'), ('--emojis', '--frames', '3')]:
            result = self.invoke(*ACC, 'media-preview', CHAT, '62', *flags, code=1)
            self.assertEqual(result['error']['code'], 'INVALID_ARGUMENT')
        for mid, page, code in [('54', '1', 'PROTECTED_MEDIA'), ('42', '1', 'EMOJI_NOT_FOUND'),
                                ('62', '2', 'EMOJI_NOT_FOUND')]:
            result = self.invoke(*ACC, 'media-preview', CHAT, mid, '--emojis', '--emoji-page', page, code=1)
            self.assertEqual(result['error']['code'], code)
        self.assertFalse((self.home / 'emoji-lookups').exists())
        result = self.invoke(*ACC, 'media-preview', CHAT, '62', '--emojis', '--max-bytes', '1', code=1)
        self.assertEqual(result['error']['code'], 'SIZE_LIMIT')
        self.assertFalse((self.home / 'streams').exists())

    def test_layout_schema_and_grant(self):
        if not wire.SDK:
            self.skipTest('needs mcp')
        from tgharness.mcp_server import Bridge
        from tgharness.core.limits import cost
        self.assertNotIn('tg_media_preview', Bridge([wire.ALLOW]).tools)
        check = Bridge([wire.ALLOW], download_mib=1, profile='assistant').validators['tg_media_preview']
        opts = dict(account='work', chat_id=CHAT, message_id=62, layout=True)
        self.assertTrue(check.is_valid(opts))
        self.assertTrue(check.is_valid(dict(opts, emoji_page=2, frames=3, allow_original=True)))
        for opt in [dict(album=True), dict(emojis=True), dict(frames=3), dict(emoji_page=0),
                    dict(emoji_id='91', frames=3, allow_original=True), dict(max_bytes=1048577), dict(layout=1)]:
            self.assertFalse(check.is_valid(dict(opts, **opt)), opt)
        self.assertEqual(cost('media_preview', opts), cost('media_preview', {'emojis': True}))

    def test_layout_direct_without_assets_and_ipc_protection(self):
        from test_message_layout import native
        if not native():
            self.skipTest('needs PangoCairo')
        result = self.invoke(*ACC, '--direct', 'media', 'preview', CHAT, '42', '--layout')
        self.assertTrue(result['data']['reconstruction'])
        self.assertEqual(result['data']['input_bytes'], 0)
        self.assertEqual(result['data']['items'], [])
        self.assertEqual(Path(result['data']['path']).stat().st_mode & 0o777, 0o600)
        self.start_server()
        r = self.invoke(*ACC, 'media-preview', CHAT, '54', '--layout', code=1)
        self.assertEqual(r['error']['code'], 'PROTECTED_MEDIA')
        self.assertFalse((self.home / 'emoji-lookups').exists())
        self.assertFalse((self.home / 'streams').exists())

    def test_fitting_emoji_thumbnails(self):
        (self.home / 'large-thumb').touch()
        path = self.home / 'emoji.webp'
        path.write_bytes(path.read_bytes().ljust(1024, b' '))
        self.start_server()
        self.invoke(*ACC, 'limits-set', '--read', '120', '--burst', '12')
        single = ('--account', 'work', 'emoji', CHAT, '62', '--id', '9007199254740993')
        sheet = (*ACC, 'media-preview', CHAT, '62', '--emojis')
        for args in (single, sheet):
            failed = self.invoke(*args, '--max-bytes', '1023', code=1)
            self.assertEqual(failed['error']['code'], 'SIZE_LIMIT')
        self.assertFalse((self.home / 'streams').exists())
        for args, field in ((single, 'size'), (sheet, 'input_bytes')):
            data = self.invoke(*args, '--max-bytes', '1024')['data']
            self.assertEqual(data[field], 1024)
        self.assertEqual((self.home / 'streams').read_text().splitlines(), ['thumb', 'thumb'])

    def test_one_call_thumbnail_deduplicates_and_never_fetches_animation(self):
        result = self.invoke(*ACC, '--direct', 'media', 'preview', CHAT, '62', '--emojis')
        data = result['data']
        self.assertEqual(data['ref'], f'm1:202:{CHAT}:62:7')
        self.assertEqual(len(data['items']), 1)
        item = data['items'][0]
        self.assertEqual(item['emoji_id'], '9007199254740993')
        self.assertEqual([o['source'] for o in item['occurrences']], ['caption', 'reaction'])
        self.assertEqual(item['source'], 'thumbnail')
        self.assertEqual(item['format'], 'tgs')
        self.assertNotIn('times_ms', item)
        self.assertEqual((self.home / 'streams').read_text().splitlines(), ['thumb'])
        self.assertEqual(Path(data['path']).stat().st_mode & 0o777, 0o600)
        from PIL import Image
        with Image.open(data['path']) as image:
            self.assertEqual(image.format, 'JPEG')
            self.assertGreater(image.getpixel((image.width // 2, image.height // 2))[1], 210)
        self.assertFalse((self.home / 'writes').exists())

    open_mcp = wire.Wire.open_mcp
    close_mcp = wire.Wire.close_mcp
    send_request = wire.Wire.send_request
    rpc = wire.Wire.rpc
    tool = wire.Wire.tool

    @unittest.skipUnless(wire.SDK, 'install mcp extra')
    def test_mcp_schema_and_grants(self):
        from tgharness.mcp_server import Bridge
        self.assertNotIn('tg_media_preview', Bridge([wire.ALLOW]).tools)
        check = Bridge([wire.ALLOW], download_mib=1, profile='assistant').validators['tg_media_preview']
        opts = dict(account='work', chat_id=CHAT, message_id=62, emojis=True)
        self.assertTrue(check.is_valid(opts))
        self.assertTrue(check.is_valid(dict(opts, emoji_page=2, frames=3, allow_original=True)))
        for change in [dict(album=True), dict(emoji_page=0), dict(emojis=False, emoji_page=1),
                       dict(frames=3), dict(emoji_id='91', frames=3, allow_original=True),
                       dict(max_bytes=1048577), dict(emojis=1)]:
            self.assertFalse(check.is_valid(dict(opts, **change)), change)

    @unittest.skipUnless(wire.SDK and TGS and VIDEO, 'install mcp and frames extras plus ffmpeg')
    def test_bot_menu_and_caption_one_inline_sheet(self):
        from PIL import Image
        movie(self.home, sticker=True)
        (self.home / 'clip').rename(self.home / 'menu.webm')
        sticker(self.home)
        (self.home / 'bot-menu').touch()
        self.start_server()
        self.invoke(*ACC, 'limits-set', '--read', '120', '--burst', '12')
        self.open_mcp('--profile', 'assistant', '--allow', 'work:73', '--download-mib', '1')
        opts = dict(account='work', chat_id='73', message_id=62, emojis=True, allow_original=True)
        self.assertEqual(self.tool('media_preview', **dict(opts, chat_id=CHAT))['error']['code'], 'ACCESS_DENIED')
        (self.home / 'peer-protection').touch()
        self.assertEqual(self.tool('media_preview', **opts)['error']['code'], 'PROTECTED_CONTENT')
        (self.home / 'peer-protection').unlink()
        self.assertFalse((self.home / 'emoji-lookups').exists())
        self.assertEqual(self.tool('media_preview', **dict(opts, max_bytes=1))['error']['code'], 'SIZE_LIMIT')
        self.assertFalse((self.home / 'streams').exists())
        result = self.rpc('tools/call', name='tg_media_preview', arguments=opts)['result']
        self.assertFalse(result['isError'], result)
        obj = result['structuredContent']
        self.assertFalse(obj['meta']['partial'])
        self.assertFalse(obj['meta']['has_more'])
        self.assertNotIn('PRIVATE_CALLBACK', json.dumps(result))
        self.assertNotIn('_image', json.dumps(obj))
        self.assertNotIn('path', obj['data'])
        items = obj['data']['items']
        self.assertEqual([i['index'] for i in items], [1, 2, 3])
        by_format = {i['format']: i for i in items}
        self.assertEqual(by_format['tgs']['times_ms'], [0, 67, 133])
        self.assertEqual(by_format['webm']['times_ms'], [0, 500, 1000])
        self.assertNotIn('times_ms', by_format['webp'])
        self.assertEqual(by_format['webp']['occurrences'], [dict(source='inline_button', row=1, column=2, label='خرید')])
        self.assertEqual(by_format['tgs']['count'], 3)
        self.assertEqual(result['content'][1]['mimeType'], 'image/jpeg')
        jpeg = base64.b64decode(result['content'][1]['data'], validate=True)
        self.assertLessEqual(len(jpeg), 256 * 1024)
        with Image.open(BytesIO(jpeg)) as image:
            image.load()
            self.assertEqual(image.format, 'JPEG')
            # Red moving square, green icon and blue video sample are visible.
            colors = list(image.resize((64, 64)).get_flattened_data())
            for i in range(3):
                self.assertTrue(any(rgb[i] > 185 and max(rgb[(i+1)%3], rgb[(i+2)%3]) < 80 for rgb in colors))
        self.assertEqual(len((self.home / 'streams').read_text().splitlines()), 3)
        self.assertEqual(len((self.home / 'emoji-lookups').read_text().splitlines()), 2)
        self.assertFalse((self.home / 'writes').exists())
        self.assertFalse(list((self.home / 'downloads').iterdir()))

        (self.home / 'streams').unlink()  # Trigger the edit during this transfer, not at first read.
        (self.home / 'change-menu').touch()
        changed = self.rpc('tools/call', name='tg_media_preview', arguments=opts)['result']
        self.assertEqual(changed['structuredContent']['error']['code'], 'MEDIA_CHANGED')
        self.assertEqual([c['type'] for c in changed['content']], ['text'])

    @unittest.skipUnless(wire.SDK and TGS and VIDEO, 'install mcp and frames extras plus ffmpeg')
    def test_layout_menu_caption_art_and_changed_text(self):
        from PIL import Image
        from test_message_layout import native
        if not native():
            self.skipTest('needs PangoCairo')
        movie(self.home, sticker=True)
        (self.home / 'clip').rename(self.home / 'menu.webm')
        sticker(self.home)
        (self.home / 'bot-menu').touch()
        self.start_server()
        self.invoke(*ACC, 'limits-set', '--read', '120', '--burst', '12')
        self.open_mcp('--profile', 'assistant', '--allow', 'work:73', '--download-mib', '1')
        opts = dict(account='work', chat_id='73', message_id=62, layout=True, allow_original=True)
        result = self.rpc('tools/call', name='tg_media_preview', arguments=opts)['result']
        self.assertFalse(result['isError'], str(result)[:260])
        obj = result['structuredContent']
        self.assertFalse(obj['meta']['partial'], obj['meta'])
        self.assertNotIn('PRIVATE_CALLBACK', json.dumps(result))
        self.assertNotIn('path', obj['data'])
        self.assertTrue(obj['data']['reconstruction'])
        self.assertEqual(obj['data']['button_order'], 'wire_ltr')
        art = obj['data']['items']
        self.assertEqual([o['source'] for o in art[0]['occurrences']], ['caption', 'reaction', 'inline_button'])
        self.assertEqual(art[0]['times_ms'], [0, 67, 133])
        self.assertEqual(art[2]['times_ms'], [0, 500, 1000])
        self.assertEqual(art[1]['occurrences'][0]['label'], 'خرید')
        buttons = [i['occurrences'][-1]['box'] for i in art]
        self.assertEqual([b[0] for b in buttons], sorted({b[0] for b in buttons}))
        self.assertEqual(len(set(b[1] for b in buttons)), 1)
        self.assertGreater(buttons[0][1], art[0]['occurrences'][0]['box'][1])
        jpeg = base64.b64decode(result['content'][1]['data'], validate=True)
        with Image.open(BytesIO(jpeg)) as im:
            self.assertEqual(im.format, 'JPEG')
            x, y, side = buttons[1]
            r, g, b = im.getpixel((x + side // 2, y + side // 2))
            self.assertTrue(g > 200 and max(r, b) < 80)
        self.assertEqual(len((self.home / 'streams').read_text().splitlines()), 3)
        self.assertFalse((self.home / 'writes').exists())
        self.assertFalse(list((self.home / 'downloads').iterdir()))
        (self.home / 'streams').unlink()
        (self.home / 'change-text').touch()
        changed = self.rpc('tools/call', name='tg_media_preview', arguments=opts)['result']
        self.assertEqual(changed['structuredContent']['error']['code'], 'MEDIA_CHANGED')
        self.assertEqual([c['type'] for c in changed['content']], ['text'])

    def test_missing_doc_and_missing_thumbnail_keep_the_available_icon(self):
        (self.home / 'bot-menu').touch()
        (self.home / 'omit-emoji').touch()
        for name in ('clip', 'menu.webm'):
            (self.home / name).write_bytes(b'not authorized for motion')
        self.start_server()
        result = self.invoke(*ACC, 'media-preview', '73', '62', '--emojis')
        self.assertTrue(result['meta']['partial'])
        first, static, last = result['data']['items']
        self.assertEqual(first['error'], 'NO_PREVIEW')
        self.assertEqual(static['format'], 'webp')
        self.assertEqual(static['index'], 2)
        self.assertEqual(last['error'], 'EMOJI_NOT_FOUND')
        self.assertEqual((self.home / 'streams').read_text().splitlines(), [static['emoji_id']])
        self.assertTrue(Path(result['data']['path']).is_file())

    def test_pages_are_deduplicated_before_slicing(self):
        from types import SimpleNamespace
        from tgharness.operations.emoji_sheet import _inventory
        msg = SimpleNamespace(text='11111111111112345678', entities=[])
        for pos, digit in enumerate(msg.text):
            msg.entities.append(SimpleNamespace(custom_emoji_id=digit, offset=pos, length=1))
        first, total = _inventory(msg, 1)
        second, _ = _inventory(msg, 2)
        self.assertEqual(total, 8)
        self.assertEqual([i['emoji_id'] for i in first], list('123456'))
        self.assertEqual([i['emoji_id'] for i in second], list('78'))
        self.assertEqual(first[0]['count'], 13)
        self.assertEqual(len(first[0]['occurrences']), 12)
