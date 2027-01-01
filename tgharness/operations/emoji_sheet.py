"""Make one page of message-bound custom emoji visible without opening buttons or sets."""
import asyncio
import base64
import importlib.util
import os

from ..core.config import config
from ..core.errors import HarnessError
from ..core.refs import format_ref, target
from ..core.views import topic
from . import emoji, frames
from .media import _cache_access, _collision, _fetch_asset, protected, save_asset
from .preview import _render, _slot

PAGE = 6
MAX_LOCATIONS = 12


def _inventory(message, page):
    groups = {}
    for occurrence in emoji.occurrences(message):
        if emoji.valid(occurrence['id']):
            groups.setdefault(occurrence['id'], []).append(occurrence)
    start = (page - 1) * PAGE
    items = []
    for index, eid in enumerate(list(groups)[start:start + PAGE], 1):
        locations = []
        for row in groups[eid][:MAX_LOCATIONS]:
            # Only visible location metadata. Button actions never enter the output.
            locations.append({k: v[:96] if isinstance(v, str) else v for k, v in row.items()
                              if k in ('source', 'offset', 'length', 'row', 'column', 'label')})
        items.append(dict(index=index, emoji_id=eid, occurrences=locations, count=len(groups[eid])))
    return items, len(groups)


def _select(doc, item, allow, budget=emoji.MAX_PREVIEW):
    codec = frames.FORMATS.get(doc.mime_type)
    item['format'] = emoji.FORMATS.get(doc.mime_type, 'unknown')
    original = allow
    if allow and codec and not importlib.util.find_spec('rlottie_python' if codec == 'tgs' else 'av'):
        original = False
        item['motion_error'] = 'CODEC_UNAVAILABLE'
    try:
        file_id, size, thumb = emoji._asset(doc, original, budget)
    except HarnessError as exc:
        if exc.code != 'NO_PREVIEW':
            raise
        item['error'] = item.get('motion_error', exc.code)
        return None, 0, 'missing'
    if type(size) is not int or not 0 < size <= (emoji.MAX_ORIGINAL if original else emoji.MAX_PREVIEW):
        raise HarnessError('SIZE_LIMIT', 'Emoji exceeds the per-file cap.', 'Check the selected message.')
    item['source'] = 'thumbnail' if thumb else 'original'
    return file_id, size, 'still' if thumb or not codec else codec


async def _build(app, items, allow, count, budget, *, docs=None, plan=None):
    scene = plan.encode() if plan else None
    if items and docs is None:
        docs = await emoji.documents(app, [item['emoji_id'] for item in items], allow_missing=True)
    jobs = []
    for item in items:
        if item['emoji_id'] not in docs:
            item['error'] = 'EMOJI_NOT_FOUND'
            jobs.append((None, 0, 'missing'))
            continue
        doc, attr = docs[item['emoji_id']]
        item['fallback'] = (attr.alt or '')[:64]
        if getattr(attr, 'text_color', False):
            item['recolorable'] = True
        jobs.append(_select(doc, item, allow))
    total = sum(size for _, size, _ in jobs)
    # Keep full quality when possible. Shrink only as many items as needed,
    # before opening any streams. Explicit originals are never substituted.
    for i, (_, size, _) in enumerate(jobs):
        if total <= budget:
            break
        item = items[i]
        if size and (not allow or 'motion_error' in item):
            jobs[i] = _select(docs[item['emoji_id']][0], item, allow, budget - (total - size))
            total += jobs[i][1] - size
    if total > budget:
        raise HarnessError('SIZE_LIMIT', 'Emoji page exceeds the total byte budget.',
                           'Request a thumbnail sheet or inspect individual IDs within the grant.')
    parts = [await _fetch_asset(app, key, size) if key else b'' for key, size, _ in jobs]
    codecs = [codec for _, _, codec in jobs]
    if plan:
        status, image = await _render([scene, *parts], ['layout', codecs, count])
        status = plan.accept(status)
    else:
        status, image = await _render(parts, ['emoji', codecs, count])
    if len(status) != len(items):
        raise HarnessError('PREVIEW_FAILED', 'Incomplete emoji index.', 'Check the preview worker.')
    for item, result in zip(items, status):
        if isinstance(result, str):
            item.setdefault('error', result)
        elif result == [0]:
            # A complete one-frame original can be a vector, not just a WebP.
            item['single_frame'] = True
        elif result:
            item['times_ms'] = result
    if not image:
        if any(item.get('error') == 'CODEC_UNAVAILABLE' for item in items):
            raise frames.failure('CODEC_UNAVAILABLE')
        raise HarnessError('NO_PREVIEW', 'No emoji on this page could be rendered.',
                           'Check the formats. Animation without a thumbnail requires approved originals.')
    return total, image


async def render_sheet(app, args, chat, msg, owner, page, budget, allow, count):
    ref = format_ref(owner, chat.id, msg.id, topic(msg))
    await _cache_access(app, chat, owner)
    plan = None
    if args.get('layout'):
        from .message_layout import prepare, snapshot
        from ..core.views import AUTO, project
        row = project(msg, AUTO)
        version = snapshot(msg, row)
        plan = prepare(msg, page, row)
        items, total = plan.items, len(plan.slots)
    else:
        items, total = _inventory(msg, page)
        if not items:
            raise emoji.missing()
    inline = args.get('_inline')
    kind = 'layout' if plan else 'emojis'
    name = f'{chat.id}_{msg.id}_{kind}_{page}_{count if allow else 0}.jpg'
    with _slot():
        if not inline and os.path.lexists(config.download_dir / name):
            raise _collision()
        try:
            size, image = await asyncio.wait_for(_build(app, items, allow, count, budget, plan=plan), 30)
        except asyncio.TimeoutError:
            raise HarnessError('PREVIEW_TIMEOUT', 'Emoji preview deadline reached.',
                               'Try a thumbnail or one emoji.') from None
        # A bot may have edited or replaced its menu during the transfer.
        current, fresh, uid = await target(app, args, identify=True)
        await _cache_access(app, current, uid)
        if (protected(current, fresh) or ref != format_ref(uid, current.id, fresh.id, topic(fresh))
                or (snapshot(fresh) != version if plan else emoji.occurrences(msg) != emoji.occurrences(fresh))):
            raise HarnessError('MEDIA_CHANGED', 'Emoji or access changed.', 'Inspect the message again.')
        partial = any('error' in i or 'motion_error' in i or i['count'] > len(i['occurrences'])
                      or ('times_ms' in i and len(i['times_ms']) < count) for i in items)
        data = dict(ref=ref, items=items, unique_count=total, page=page,
                    mime_type='image/jpeg', size=len(image), input_bytes=size)
        meta = dict(partial=partial, has_more=page * PAGE < total)
        if plan:
            data.update(reconstruction=True, button_order='wire_ltr', warnings=sorted(plan.warnings))
            meta['partial'] |= bool(plan.warnings)
        if meta['has_more']:
            meta['next_emoji_page'] = page + 1
        if inline:
            data['_image'] = base64.b64encode(image).decode('ascii')
        else:
            data['path'] = save_asset(name, image)
        return data, meta
