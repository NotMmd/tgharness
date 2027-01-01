"""Raw offline inbox fixture. Reject any call other than the two expected reads."""
from io import BytesIO
from pathlib import Path

from pyrogram import raw
from pyrogram.raw.core import TLObject

r = raw.types


def dialog(peer, top, count, *, mentions=0, marked=False):
    return r.Dialog(peer=peer, top_message=top, read_inbox_max_id=top-count, read_outbox_max_id=0,
                    unread_count=count, unread_mentions_count=mentions, unread_mark=marked,
                    unread_reactions_count=0, unread_poll_votes_count=0, notify_settings=r.PeerNotifySettings())


def message(peer, mid, text, **kwargs):
    return r.Message(peer_id=peer, id=mid, date=1735819200+mid, message=text, **kwargs)


def respond(query):
    team = r.PeerChat(chat_id=7)
    direct = r.PeerUser(user_id=11)
    marked = r.PeerUser(user_id=12)
    mina = r.PeerUser(user_id=83)
    users = [r.User(id=83, first_name="مینا"), r.User(id=11, first_name="user11"),
             r.User(id=12, first_name="user12"), r.User(id=202, first_name="me")]
    chats = [r.Chat(id=7, title="team", photo=r.ChatPhotoEmpty(), participants_count=8, date=1, version=1)]
    top = message(team, 42, "latest", from_id=mina)
    with Path("inbox-calls").open("a") as log:
        if isinstance(query, raw.functions.messages.GetDialogs):
            print("dialogs", query.folder_id, query.limit, file=log)
            assert not query.exclude_pinned
            dialogs = [dialog(direct, 41, 1), dialog(marked, 45, 0, marked=True), dialog(team, 42, 2, mentions=1)]
            messages = [message(direct, 41, "private"), message(marked, 45, "marked"), top]
            if Path("busy").exists():
                dialogs, messages, chats = [], [], []
                for i in range(1, 51):
                    group = r.PeerChat(chat_id=i)
                    chats.append(r.Chat(id=i, title=f"team {i}", photo=r.ChatPhotoEmpty(),
                                        participants_count=8, date=1, version=1))
                    dialogs.append(dialog(group, 100+i, 2))
                    messages.append(message(group, 100+i, "latest", from_id=mina))
            if query.folder_id == 1:
                dialogs, messages = [], []
                if Path("channel").exists():
                    channel = r.PeerChannel(channel_id=1234567890)
                    chats.append(r.Channel(id=1234567890, title="forum", photo=r.ChatPhotoEmpty(),
                                           date=1, forum=True, megagroup=True))
                    dialogs = [dialog(channel, 41, 1, mentions=1)]
                    messages = [message(channel, 41, "Mina", from_id=mina,
                                        entities=[r.MessageEntityMentionName(offset=0, length=4, user_id=202)],
                                        reply_to=r.MessageReplyHeader(forum_topic=True, reply_to_msg_id=7))]
            if Path("raw-dialogs").exists():
                assert query.limit >= len(dialogs)
                result = r.messages.Dialogs(dialogs=dialogs, messages=messages, users=users, chats=chats)
                return TLObject.read(BytesIO(result.write()))
            result = r.messages.DialogsSlice(count=len(dialogs), dialogs=dialogs[:query.limit],
                                             messages=messages[:query.limit], users=users, chats=chats)
        else:
            assert isinstance(query, raw.functions.messages.GetHistory)
            print("history", -query.peer.chat_id, query.limit, file=log)
            if Path("busy").exists():
                i = query.peer.chat_id
                group = r.PeerChat(chat_id=i)
                msgs = [message(group, 100+i, "latest", from_id=mina),
                        message(group, 99+i, "earlier", from_id=mina)]
                return TLObject.read(BytesIO(r.messages.Messages(messages=msgs, users=users, chats=[], topics=[]).write()))
            assert query.peer.chat_id == 7
            if Path("history-denied").exists():
                from pyrogram.errors import ChannelPrivate
                raise ChannelPrivate()
            if Path("history-flood").exists():
                raise type("FloodPremiumWait", (Exception,), {"value": 45})()
            earlier = message(team, 41, "👋 @OFFICE سلام", mentioned=True, from_id=mina,
                              entities=[r.MessageEntityMention(offset=3, length=7)],
                              reply_to=r.MessageReplyHeader(reply_to_msg_id=40))
            parent = message(team, 40, "PRIVATE_PARENT", from_id=r.PeerUser(user_id=202), out=True)
            if Path("foreign-parent").exists():
                parent.peer_id = direct
            if Path("external-reply").exists():
                earlier.reply_to.reply_to_peer_id = direct
                earlier.entities = None
            result = r.messages.Messages(messages=[top, earlier, earlier, parent], users=users, chats=chats, topics=[])
    return TLObject.read(BytesIO(result.write()))