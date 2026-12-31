"""Map Telegram UTF-16 ranges to display-only runs. No actor, action or URL in the worker model."""
import json

from ..core.checkpoints import digest
from ..core.errors import HarnessError
from ..core.views import AUTO, menu_digest, project
from . import emoji


def snapshot(msg, row=None):
    if row is None:
        row = project(msg, AUTO)
    return digest(row, menu_digest(msg, row))


def rich_content(tree):
    """Flatten the bounded display tree, tracking spans by construction, not alt lookup."""
    from ..core.rich import _CHILDREN
    styles = {'TextUrl': 'text_link', 'TextBold': 'bold', 'TextItalic': 'italic',
              'TextUnderline': 'underline', 'TextStrike': 'strikethrough'}
    parts, entities = [], []
    units = 0

    def append(text):
        nonlocal units
        parts.append(text)
        units += len(text.encode('utf-16-le')) // 2

    def visit(node):
        if not node:
            return
        if isinstance(node, str):
            append(node)
            return
        kind = node['type']
        if kind == 'TextSpoiler' or node.get('spoiler'):
            raise HarnessError('UNSUPPORTED_MESSAGE', 'Spoiler not reconstructed.', 'Review in Telegram.')
        start = units
        if kind == 'TextCustomEmoji':
            append(node.get('alt') or '□')
            entities.append(dict(type='custom_emoji', custom_emoji_id=node.get('document_id'),
                                 offset=start, length=units - start))
            return
        for key in _CHILDREN:
            value = node.get(key)
            if not value:
                continue
            if units > start:
                append('\n')
            for i, child in enumerate(value if isinstance(value, list) else [value]):
                if i and key != 'texts':
                    append('\t' if key == 'cells' else '\n')
                visit(child)
        if kind in styles and units > start:
            entities.append(dict(type=styles[kind], offset=start, length=units - start))

    visit(tree)
    return ''.join(parts), entities


class Plan:
    def __init__(self, page):
        self.page = page
        self.items = []
        self.locations = []
        self.slots = {}
        self.blocks = []
        self.warnings = set()

    def mark(self, block, start, end, eid, **location):
        from .emoji_sheet import PAGE
        if not emoji.valid(eid) or len(self.locations) >= 64:
            self.warnings.add('omitted_icons')
            return
        position = self.slots.setdefault(eid, len(self.slots)) - (self.page - 1) * PAGE
        index = 0
        place = None
        if 0 <= position < PAGE:
            index = position + 1
            if position == len(self.items):
                self.items.append(dict(index=index, emoji_id=eid, occurrences=[], count=0))
            item = self.items[position]
            place = dict(source=block['kind'], **location)
            item['occurrences'].append(place)
            item['count'] += 1
        else:
            self.warnings.add('other_emoji_pages')
        self.locations.append(place)
        block['spans'].append([start, end, index])

    def block(self, kind, text, **fields):
        text = str(text)  # The fork's Str slices UTF-16 units, not Python characters.
        if len(text) > 4096 or '\x00' in text:
            self.warnings.add('text_partial')
        block = dict(kind=kind, text=text[:4096].replace('\x00', '�'), spans=[], styles=[], **fields)
        self.blocks.append(block)
        return block

    def body(self, kind, text, entities):
        block = self.block(kind, text)
        units = 0
        positions = {0: 0}
        for idx, char in enumerate(block['text']):
            units += 1 + (ord(char) > 65535)
            positions[units] = idx + 1
        icons = []
        for e in entities[:256]:
            if e['type'] == 'spoiler':
                raise HarnessError('UNSUPPORTED_MESSAGE', 'Spoiler text not reconstructed.', 'Review in Telegram.')
            start, length = e['offset'], e['length']
            if (type(start) is not int or type(length) is not int or length <= 0
                    or start not in positions or start + length not in positions):
                self.warnings.add('invalid_span')
                continue
            a, b = positions[start], positions[start + length]
            tag = e['type']
            if tag == 'custom_emoji':
                icons.append((a, b, start, length, e.get('custom_emoji_id')))
            elif tag in ('text_link', 'url', 'bold', 'italic', 'underline', 'strikethrough'):
                block['styles'].append([a, b, 'link' if tag in ('text_link', 'url') else tag])
        if len(entities) > 256:
            raise HarnessError('UNSUPPORTED_MESSAGE', 'Too many entities.', 'Inspect the structured message.')
        for a, b, start, length, eid in sorted(icons, key=lambda span: span[0]):
            if block['spans'] and a < block['spans'][-1][1]:
                self.warnings.add('overlapping_icons')
                continue
            self.mark(block, a, b, eid, offset=start, length=length)

    def encode(self):
        raw = json.dumps(self.blocks, ensure_ascii=False, separators=(',', ':')).encode()
        if len(raw) > 128 * 1024:
            raise HarnessError('SIZE_LIMIT', 'Layout too large.', 'Inspect message details instead.')
        return raw

    def accept(self, status):
        if status.get('error') == 'LAYOUT_UNAVAILABLE':
            raise HarnessError('PREVIEW_UNAVAILABLE', 'Text renderer unavailable.',
                               'Install PangoCairo and fonts on the session owner.')
        if len(status['boxes']) != len(self.locations):
            raise HarnessError('PREVIEW_FAILED', 'Incomplete placement map.', 'Check the preview worker.')
        self.warnings.update(status['warnings'])
        for place, box in zip(self.locations, status['boxes']):
            if place is not None and box is not None:
                place['box'] = box
        return status['items']


def prepare(msg, page, row=None):
    if row is None:
        row = project(msg, AUTO)
    plan = Plan(page)
    quote = row.get('quote')
    if quote:
        plan.body('quote', quote['text'], quote.get('entities', []))
    for kind in ('text', 'caption'):
        value = getattr(msg, kind, None)
        if value:
            plan.body(kind, value, [e for e in row.get('entities', []) if e.get('source', kind) == kind])
    if row.get('is_rich'):
        text, entities = rich_content(row['rich_message'])
        if text:
            plan.body('rich', text, entities)
        plan.warnings.add('rich_flattened')
    if row.get('reactions'):
        block = plan.block('reaction', '')
        for reaction in row['reactions'][:16]:
            if block['text']:
                block['text'] += '     '
            start = len(block['text'])
            if reaction.get('custom_emoji_id'):
                plan.mark(block, start, start + 1, reaction['custom_emoji_id'])
                block['text'] += '□'
            else:
                block['text'] += (reaction.get('emoji') or '?')[:32]
            block['text'] += ' ' + str(reaction['count'])
        if len(row['reactions']) > 16:
            plan.warnings.add('reactions_partial')
    for button in row.get('buttons', []):
        label = button.get('label', '')
        icon = button.get('custom_emoji_id')
        pos = dict(row=button['row'], column=button['column'])
        block = plan.block(button['source'], ('□ ' if icon else '') + label, **pos)
        if icon:
            plan.mark(block, 0, 1, icon, label=label, **pos)
    if row.get('buttons_partial'):
        plan.warnings.add('buttons_partial')
    if not plan.blocks:
        raise HarnessError('NO_PREVIEW', 'No text or menu.', 'Check media-info instead.')
    if page > 1 and not plan.items:
        raise emoji.missing()
    return plan
