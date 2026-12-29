"""Wire order, not guessed screen coordinates. Never expose a button action."""


def markup_for(msg):
    return getattr(getattr(msg, "_raw", None), "reply_markup", None) or getattr(msg, "reply_markup", None)


def layout(markup):
    if markup is None:
        return
    from pyrogram.raw import types as raw

    # Prefer the wire layout: a button unsupported by the parser can become None.
    wire = isinstance(markup, (raw.ReplyInlineMarkup, raw.ReplyKeyboardMarkup))
    if wire:
        source = "inline_button" if isinstance(markup, raw.ReplyInlineMarkup) else "reply_button"
        keyboard = (row.buttons for row in markup.rows)
    elif getattr(markup, "inline_keyboard", None) is not None:
        source, keyboard = "inline_button", markup.inline_keyboard
    else:
        source, keyboard = "reply_button", getattr(markup, "keyboard", None)
    for row, buttons in enumerate(keyboard or (), 1):
        for column, button in enumerate(buttons, 1):
            icon = getattr(button.style, "icon", None) if wire else getattr(button, "icon_custom_emoji_id", None)
            text = button if isinstance(button, str) else getattr(button, "text", None)
            yield source, row, column, text, icon
