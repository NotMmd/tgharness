"""End-to-end emoji pack reads, visual selection and private annotations."""
import base64
from io import BytesIO
import json
from pathlib import Path
import unittest

from .base import OfflineCase
from . import test_mcp_stdio as wire
from .test_frames import TGS, sticker
from .test_preview import ACC, PILLOW

PACK = 'https://t.me/addemoji/AgentArt'
ID = '9007199254740993'
GRANT = ('--allow-pack', 'work:AgentArt')


class Pack(OfflineCase):
    open_mcp = wire.Wire.open_mcp
    close_mcp = wire.Wire.close_mcp
    send_request = wire.Wire.send_request
    rpc = wire.Wire.rpc
    tool = wire.Wire.tool

    def setUp(self):
        super().setUp()
        self.configure()

    @unittest.skipUnless(wire.SDK, 'install mcp extra')
    def test_semantic_memory_no_media_for_caption_and_reaction(self):
        from .test_preview import CHAT
        self.start_server()
        self.invoke(*ACC, 'limits-set', '--read', '120', '--burst', '12')
        self.open_mcp(*GRANT, '--allow', wire.ALLOW, '--profile', 'assistant', '--emoji-library', 'edit')
        scope = dict(account='work', pack=PACK, emoji_id=ID)
        info = self.tool('emoji_pack', **scope)['data']['pack']
        key = dict(scope, pack_version=info['version'])
        saved = self.tool('emoji_note', **key, description='تکان دادن دست', interpretation='شاید خداحافظی')
        self.assertTrue(saved['ok'], saved)
        note = saved['data']['note']
        self.assertEqual(note['pack_version'], info['version'])
        hit = self.invoke(*ACC, '--agent', 'emoji-pack', PACK, '--query', 'خداحافظي')['data']['items']
        self.assertEqual(hit[0]['note_state'], 'current')
        self.assertEqual(hit[0]['note'], note)
        target = dict(account='work', chat_id=CHAT, message_id=62)
        self.assertNotIn('recall', self.tool('reactions', **target)['data'])
        args = dict(target, recall_pack='AgentArt')
        got = self.tool('reactions', **args)
        self.assertTrue(got['ok'], got)
        self.assertEqual([r['source'] for r in got['data']['custom_emoji']], ['caption', 'reaction'])
        recalled = got['data']['recall']
        self.assertEqual(recalled['pack'], info)
        self.assertEqual(recalled['items'], [dict(emoji_id=ID, state='current', note=note)])
        cli = self.invoke('--agent', *ACC, 'reactions', CHAT, '62', '--recall-pack', PACK)
        self.assertEqual(cli['data']['recall'], recalled)
        clear = self.tool('emoji_note', **key, clear_interpretation=True, revision=note['revision'])
        self.assertTrue(clear['ok'], clear)
        new = clear['data']['note']
        self.assertNotIn('interpretation', new)
        self.assertNotEqual(new['revision'], note['revision'])
        self.assertEqual(self.tool('reactions', **args)['data']['recall']['items'][0]['note'], new)
        (self.home / 'pack-changed').touch()
        stale = self.tool('reactions', **args)['data']['recall']
        self.assertEqual(stale['items'], [dict(emoji_id=ID, state='stale')])
        review = self.tool('emoji_pack', **scope)['data']['items'][0]
        self.assertEqual(review['note_state'], 'stale')
        self.assertEqual(review['note']['revision'], new['revision'])
        self.assertFalse((self.home / 'streams').exists())
        self.assertFalse((self.home / 'writes').exists())
        self.assertFalse((self.home / 'emoji-lookups').exists())

    @unittest.skipUnless(wire.SDK, 'install mcp extra')
    def test_recall_grant_intersection_and_batch(self):
        from tgharness.mcp_server import Bridge
        from .test_preview import CHAT
        from tgharness.core.limits import cost
        args = dict(chat_id=CHAT, message_id=62, recall_pack='AgentArt')
        flags = dict(allow_pack=['work:AgentArt'], emoji_library='read')
        for options in ({}, dict(flags, emoji_library='off'), dict(flags, profile='reader'),
                        dict(flags, tools='tg_reactions,tg_batch')):
            bridge = Bridge([wire.ALLOW], **options)
            self.assertNotIn('recall_pack', bridge.tools['tg_reactions'].input_schema['properties'])
        self.assertEqual(cost('mcp_read', dict(op='reactions', inputs=args)), 6)
        self.start_server()
        self.open_mcp('--allow', wire.ALLOW, *GRANT, '--emoji-library', 'read')
        for bad in [dict(recall_pack='NotAllowed'), dict(chat_id='73'), dict(account='other')]:
            obj = self.tool('reactions', **(dict(args, account='work') | bad))
            self.assertEqual(obj['error']['code'], 'ACCESS_DENIED')
        row = dict(id='test', op='reactions', args=args)
        reply = self.tool('batch', account='work', requests=[row])
        self.assertFalse(reply['data'][0]['ok'], reply)
        self.assertFalse((self.home / 'pack-lookup').exists())
        self.assertFalse((self.home / 'streams').exists())

    @unittest.skipUnless(wire.SDK, 'install mcp extra')
    def test_recall_read_only_bot_menu_same_fallback_and_owner_switch(self):
        from .test_preview import CHAT
        self.invoke(*ACC, 'limits-set', '--read', '120', '--burst', '12')
        info = self.invoke(*ACC, '--direct', 'emoji-pack', PACK)['data']['pack']
        saved = self.invoke(*ACC, '--direct', 'emoji-note', PACK, '--pack-version', info['version'],
                            '--id', str(int(ID) + 1), '--description', 'آیکن خرید', '--interpretation', 'فروشگاه')
        self.assertEqual(saved['data']['note']['interpretation'], 'فروشگاه')
        (self.home / 'bot-menu').touch()
        got = self.invoke('--agent', *ACC, '--direct', 'reactions', CHAT, '62', '--recall-pack', 'AgentArt')
        rows = got['data']['recall']['items']
        self.assertEqual([i['state'] for i in rows], ['unknown', 'current', 'unknown'])
        self.assertEqual(rows[1]['note'], saved['data']['note'])
        self.start_server()
        self.open_mcp('--allow', wire.ALLOW, *GRANT, '--emoji-library', 'read')
        args = dict(account='work', ref='m1:202:' + CHAT + ':62:7', recall_pack='AgentArt')
        obj = self.tool('reactions', **args)
        self.assertTrue(obj['ok'], obj)
        self.assertEqual(obj['data']['recall']['items'], rows)
        self.assertNotIn('PRIVATE_CALLBACK', json.dumps(obj))
        (self.home / 'switched').touch()
        obj = self.tool('reactions', account='work', chat_id=CHAT, message_id=62, recall_pack=PACK)
        self.assertTrue(obj['ok'], obj)
        self.assertTrue(all(i['state'] == 'unknown' and 'note' not in i for i in obj['data']['recall']['items']))
        self.assertFalse((self.home / 'streams').exists())
        self.assertFalse((self.home / 'writes').exists())

    def test_isolated_owner_library_and_legacy_observation(self):
        from .test_preview import CHAT
        from tgharness.core import emoji_library
        separate = self.home / 'private-notes'
        separate.mkdir(mode=0o700)
        self.options['env']['TGHARNESS_EMOJI_LIBRARY_ROOT'] = str(separate)
        legacy = emoji_library.edit(separate, 'work', 202, '701', ID, description='قدیمی')
        self.start_server()
        self.options['env'].pop('TGHARNESS_EMOJI_LIBRARY_ROOT')  # IPC reader cannot choose the root.
        self.invoke(*ACC, 'limits-set', '--read', '120', '--burst', '12')
        args = (*ACC, 'reactions', CHAT, '62', '--recall-pack', PACK)
        before = self.invoke(*args)['data']['recall']
        self.assertEqual(before['items'], [dict(emoji_id=ID, state='unversioned')])
        key = (*ACC, 'emoji-note', PACK, '--id', ID, '--pack-version', before['pack']['version'])
        updated = self.invoke(*key, '--description', 'بازبینی', '--revision', legacy['revision'])['data']['note']
        self.assertEqual(emoji_library.notes(separate, 'work', 202, '701')[ID], updated)
        self.assertEqual(self.invoke(*args)['data']['recall']['items'][0]['note'], updated)
        self.invoke(*key, '--revision', updated['revision'], '--delete')
        self.assertEqual(self.invoke(*args)['data']['recall']['items'][0]['state'], 'unknown')
        self.assertFalse((self.home / 'sessions' / '.tgharness-emoji-library').exists())

    def test_all_pages_without_media(self):
        result = self.invoke('--agent', *ACC, '--direct', 'emoji-pack', PACK, '--limit', '6')
        self.assertEqual(result['meta']['transport'], 'direct')
        data = result['data']
        self.assertEqual(data['pack']['count'], 8)
        self.assertEqual(data['items'][0]['emoji_id'], ID)
        self.assertNotIn('access_hash', json.dumps(data))
        self.assertNotIn('file_reference', json.dumps(data))
        self.assertEqual(result['meta']['next_after'], 6)
        self.start_server()
        args = (*ACC, 'emoji-pack', 'AgentArt', '--after', '6', '--pack-version', data['pack']['version'])
        last = self.invoke(*args)
        self.assertEqual(last['meta']['transport'], 'ipc')
        self.assertEqual([i['position'] for i in last['data']['items']], [7, 8])
        self.assertFalse(last['meta']['has_more'])
        (self.home / 'pack-changed').touch()
        self.assertEqual(self.invoke(*args, code=1)['error']['code'], 'PACK_CHANGED')
        self.assertFalse((self.home / 'streams').exists())
        self.assertFalse((self.home / 'writes').exists())
    @unittest.skipUnless(wire.SDK, 'install mcp extra')
    def test_scoped_grants(self):
        from tgharness.mcp_server import Bridge
        names = {'tg_emoji_pack', 'tg_emoji_note', 'tg_emoji_art', 'tg_emoji_save'}
        self.assertFalse(names & Bridge(['work:*'], download_mib=2).tools.keys())
        pack = dict(allow_pack=['work:AgentArt'])
        read = Bridge([], **pack)
        self.assertEqual(set(read.tools), {'tg_status', 'tg_accounts', 'tg_emoji_pack'})
        self.assertFalse(read.validators['tg_emoji_pack'].is_valid(dict(account='work', pack=PACK, unknown=True)))
        self.assertFalse(names & Bridge([], profile='reader', **pack).tools.keys())
        edit = Bridge([], profile='assistant', download_mib=1, emoji_library='edit', **pack)
        self.assertEqual(set(edit.tools), names | {'tg_status', 'tg_accounts'})
        self.assertTrue(edit.tools['tg_emoji_note'].annotations.destructive_hint)
        self.assertFalse(edit.tools['tg_emoji_save'].annotations.read_only_hint)
        args = dict(account='work', pack=PACK)
        for patch in (dict(max_bytes=1048577), dict(frames=5), dict(after=3),
                      dict(emoji_id=4), dict(_grant='other'), dict(allow_original=1)):
            self.assertFalse(edit.validators['tg_emoji_art'].is_valid(dict(args, **patch)), patch)
        with self.assertRaises(ValueError):
            Bridge([], allow_pack=['work:*'])

    @unittest.skipUnless(wire.SDK and PILLOW and TGS, 'install mcp and frames extras')
    def test_view_describe_recall_edit_and_delete(self):
        from PIL import Image
        Image.new('RGBA', (80, 80), 'lime').save(self.home / 'emoji.webp', lossless=True)
        sticker(self.home)
        self.start_server()
        self.invoke(*ACC, 'limits-set', '--read', '120', '--burst', '12')
        self.open_mcp(*GRANT, '--profile', 'assistant', '--emoji-library', 'edit', '--download-mib', '1')
        scope = dict(account='work', pack=PACK)
        for fields in (dict(account='other'), dict(pack='OtherPack')):
            self.assertEqual(self.tool('emoji_pack', **dict(scope, **fields))['error']['code'], 'ACCESS_DENIED')
        self.assertFalse((self.home / 'pack-lookup').exists())
        self.assertEqual(self.tool('emoji_art', **scope, max_bytes=1)['error']['code'], 'SIZE_LIMIT')
        self.assertFalse((self.home / 'streams').exists())
        result = self.rpc('tools/call', name='tg_emoji_art',
                          arguments=dict(scope, unknown=True, allow_original=True, frames=4))['result']
        doc = result['structuredContent']
        self.assertTrue(doc['ok'], doc)
        self.assertEqual(doc['meta']['next_after'], 6)
        items = doc['data']['items']
        self.assertEqual([i['index'] for i in items], list(range(1, 7)))
        self.assertEqual(len(items[1]['times_ms']), 4)
        with Image.open(BytesIO(base64.b64decode(result['content'][1]['data'], validate=True))) as image:
            self.assertGreater(image.getpixel((72, 88))[1], 210)
        self.assertFalse(list((self.home / 'downloads').iterdir()))
        self.assertNotIn('PRIVATE_PACK', json.dumps(doc))
        first = dict(scope, emoji_id=ID, pack_version=doc['data']['pack']['version'])
        saved = self.tool('emoji_note', **first, description='مربع سبز', tags=['خرید'])
        self.assertTrue(saved['ok'], saved)
        rev = saved['data']['note']['revision']
        self.assertEqual(self.tool('emoji_note', **first, description='oops')['error']['code'], 'NOTE_CONFLICT')
        self.assertEqual(self.tool('emoji_note', **dict(first, emoji_id='987'), description='oops')['error']['code'],
                         'EMOJI_NOT_FOUND')
        got = self.invoke('--agent', *ACC, 'emoji-pack', 'AgentArt', '--query', 'خريد سبز')['data']
        self.assertEqual(got['items'][0]['emoji_id'], ID)
        self.assertEqual(got['items'][0]['note']['revision'], rev)
        self.assertEqual(got['described'], 1)
        self.assertEqual(self.tool('emoji_pack', **scope, unknown=True)['data']['items'][0]['position'], 2)
        self.assertEqual(len((self.home / 'streams').read_text().splitlines()), 6)
        tail = self.tool('emoji_art', **scope, unknown=True, after=doc['meta']['next_after'],
                         pack_version=first['pack_version'])
        self.assertEqual([(i['index'], i['position']) for i in tail['data']['items']], [(1, 7), (2, 8)])
        update = self.tool('emoji_note', **first, revision=rev, description='سبز روشن')
        self.assertEqual(update['data']['note']['tags'], ['خرید'])
        self.assertEqual(self.tool('emoji_note', **first, revision=rev, delete=True)['error']['code'], 'NOTE_CONFLICT')
        (self.home / 'switched').touch()
        self.assertEqual(self.tool('emoji_pack', **scope)['data']['described'], 0)
        (self.home / 'switched').unlink()
        delete = self.tool('emoji_note', **first, revision=update['data']['note']['revision'], delete=True)
        self.assertTrue(delete['ok'], delete)
        self.assertEqual(self.tool('emoji_pack', **scope, query='سبز')['data']['items'], [])
        self.assertFalse((self.home / 'writes').exists())

    @unittest.skipUnless(TGS, 'install frames extra')
    def test_single_frame_vector_is_complete_not_a_truncated_animation(self):
        sticker(self.home, op=1)
        self.start_server()
        result = self.invoke(*ACC, 'emoji-art', PACK, '--id', '9007199254740994',
                             '--allow-original', '--frames', '4')
        item, = result['data']['items']
        self.assertFalse(result['meta']['partial'])
        self.assertTrue(item['single_frame'])
        self.assertEqual(item['source'], 'original')
        self.assertNotIn('times_ms', item)
        self.assertTrue(Path(result['data']['path']).is_file())

    @unittest.skipUnless(PILLOW, 'install preview extra')
    def test_cli_save_and_local_notes(self):
        from PIL import Image
        Image.new('RGBA', (64, 64), 'gold').save(self.home / 'emoji.webp', lossless=True)
        self.start_server()
        self.invoke(*ACC, 'limits-set', '--read', '120', '--burst', '12')
        seen = self.invoke(*ACC, 'emoji-art', PACK, '--id', ID)['data']
        self.assertTrue(Path(seen['path']).is_file())
        args = (PACK, '--id', ID, '--pack-version', seen['pack']['version'])
        for op in ('emoji-note', 'emoji-save'):
            self.assertEqual(self.invoke('--agent', *ACC, op, *args, code=1)['error']['code'], 'READ_ONLY')
        note = self.invoke(*ACC, 'emoji-note', *args, '--description', 'gold', '--tag', 'star')['data']['note']
        self.assertEqual(note['tags'], ['star'])
        data = self.invoke(*ACC, 'emoji-save', *args)['data']
        asset = Path(data['path'])
        self.assertEqual(asset.read_bytes(), (self.home / 'emoji.webp').read_bytes())
        self.assertEqual(asset.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.invoke(*ACC, 'emoji-save', *args, code=1)['error']['code'], 'FILE_EXISTS')
        self.assertFalse((self.home / 'writes').exists())
    @unittest.skipUnless(wire.SDK and PILLOW, 'install mcp and preview extras')
    def test_pack_only_export_and_hidden_notes(self):
        from PIL import Image
        Image.new('RGBA', (64, 64), 'gold').save(self.home / 'emoji.webp', lossless=True)
        self.start_server()
        self.invoke(*ACC, 'limits-set', '--read', '120', '--burst', '12')
        metadata = self.invoke(*ACC, 'emoji-pack', PACK)['data']
        version = metadata['pack']['version']
        self.invoke(*ACC, 'emoji-note', PACK, '--id', ID, '--pack-version', version, '--description', 'PRIVATE_LABEL')
        self.open_mcp(*GRANT, '--download-mib', '1')
        self.assertEqual(self.tool('accounts')['data'],
                         [dict(account='work', chat_ids=[], kind='user', protocol='mtproto', emoji_packs=['agentart'])])
        scope = dict(account='work', pack=PACK)
        page = self.tool('emoji_pack', **scope)
        self.assertNotIn('PRIVATE_LABEL', json.dumps(page))
        self.assertNotIn('described', page['data'])
        self.assertEqual(self.tool('emoji_pack', **scope, query='PRIVATE_LABEL')['error']['code'], 'INVALID_ARGUMENT')
        first = dict(scope, pack_version=version, emoji_id=ID)
        saved = self.tool('emoji_save', **first)
        self.assertTrue(saved['ok'], saved)
        self.assertNotIn('path', saved['data'])
        self.assertEqual((self.home / 'downloads' / saved['data']['name']).read_bytes(),
                         (self.home / 'emoji.webp').read_bytes())
        (self.home / 'pack-changed').touch()
        self.assertEqual(self.tool('emoji_save', **first)['error']['code'], 'PACK_CHANGED')
        self.assertEqual(len((self.home / 'streams').read_text().splitlines()), 1)
