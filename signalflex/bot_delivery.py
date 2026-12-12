"""Bot API sends only; personal Telegram clients are never destination senders."""
import asyncio
import json
import time
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
import httpx
from signalflex.direct_timing import current as direct_timing
from signalflex.delivery import RetryBeforeSend,PermanentFailure,DeliveryOutcomeUnknown,FloodWait


def bot_entities(entities):
    names={'Bold':'bold','Italic':'italic','Underline':'underline','Strike':'strikethrough',
        'Spoiler':'spoiler','Code':'code','Pre':'pre','TextUrl':'text_link','Url':'url','Mention':'mention',
        'Hashtag':'hashtag','Cashtag':'cashtag','BotCommand':'bot_command','Email':'email','Phone':'phone_number',
        'Blockquote':'blockquote','CustomEmoji':'custom_emoji'}
    result=[]
    for entity in entities:
        name=type(entity).__name__.removeprefix('MessageEntity')
        if name=='MentionName':
            item={'type':'text_link','url':f'tg://user?id={entity.user_id}'}
        elif name in names:
            item={'type':names[name]}
            if name=='TextUrl': item['url']=entity.url
            if name=='Pre': item['language']=entity.language
            if name=='CustomEmoji': item['custom_emoji_id']=str(entity.document_id)
            if name=='Blockquote' and getattr(entity,'collapsed',False): item['type']='expandable_blockquote'
        else:
            # Auto-detected or unknown entity types (bank card, dates, ...)
            # only add styling; drop them rather than lose the whole message.
            continue
        item.update(offset=entity.offset,length=entity.length)
        result.append(item)
    return result


def without_custom_emoji(payload):
    """The payload with custom_emoji entities removed, or None if it had none."""
    def strip(entities):
        return [e for e in entities if e.get('type')!='custom_emoji']
    changed=False
    plain=dict(payload)
    if isinstance(plain.get('entities'),list):
        kept=strip(plain['entities']);changed|=len(kept)!=len(plain['entities']);plain['entities']=kept
    if isinstance(plain.get('caption_entities'),str):
        old=json.loads(plain['caption_entities']);kept=strip(old)
        changed|=len(kept)!=len(old);plain['caption_entities']=json.dumps(kept)
    if isinstance(plain.get('media'),str):
        media=json.loads(plain['media'])
        for item in media:
            old=item.get('caption_entities') or [];kept=strip(old)
            changed|=len(kept)!=len(old);item['caption_entities']=kept
        plain['media']=json.dumps(media)
    return plain if changed else None


# Bot API sendPhoto accepts uploads up to 10 MB.
PHOTO_LIMIT_BYTES=10*1024*1024


def retry_bot(reason,seconds=60):
    error=RetryBeforeSend(seconds)
    error.reason=reason
    return error


# One keep-alive HTTPS connection to the Bot API per event loop. Opening a new
# TCP+TLS connection for every request added two extra round trips per send.
_shared_http={}
# Idle connections are reused for this long (httpx default is 5 s, shorter
# than the usual gap between signals at about 200 per hour).
KEEPALIVE_SECONDS=55


def bot_http():
    loop=asyncio.get_running_loop()
    factory=httpx.AsyncClient
    entry=_shared_http.get('client')
    if entry and entry[0] is loop and entry[1] is factory and not getattr(entry[2],'is_closed',False):
        return entry[2]
    client=factory(timeout=60,follow_redirects=False,trust_env=False,
        limits=httpx.Limits(max_connections=10,max_keepalive_connections=2,keepalive_expiry=KEEPALIVE_SECONDS))
    _shared_http['client']=(loop,factory,client)
    return client


# Telegram's flood limit is per bot: once it answers 429, every worker waits
# until retry_after instead of spending requests (and retry attempts) on 429s.
_flood={}


# Successful getMe identity checks, keyed by (token, expected bot id).
_verified={}
VERIFY_TTL_SECONDS=300


class BotSender:
    def __init__(self,token,expected_id):
        self.token,self.expected_id=token,expected_id

    async def request(self,method,payload,files=None,*,sending=False):
        wait=_flood.get(self.token,0)-time.monotonic()
        if wait>0 and method!='getMe':
            raise FloodWait(max(1,int(wait+0.999)))
        try:
            options = {'data':payload,'files':files} if files else {'json':payload}
            timing = direct_timing.get()
            if timing is not None and sending and files:
                timing.begin_request()
                options['extensions'] = {'trace': timing.trace}
            response=await bot_http().post('https://api.telegram.org/bot'+self.token+'/'+method, **options)
            data=response.json()
        except (httpx.ConnectError,httpx.ConnectTimeout):
            # No connection was made, so nothing reached Telegram: a safe retry.
            raise RetryBeforeSend(5) from None
        except Exception:
            if sending: raise DeliveryOutcomeUnknown() from None
            raise RetryBeforeSend(30) from None
        if response.status_code==429 or data.get('error_code')==429:
            retry=max(1,int(data.get('parameters',{}).get('retry_after',60)))
            _flood[self.token]=max(_flood.get(self.token,0),time.monotonic()+retry)
            raise FloodWait(retry)
        if response.status_code>=500:
            if sending: raise DeliveryOutcomeUnknown()
            raise RetryBeforeSend(30)
        if not data.get('ok'):
            description=str(data.get('description','')).lower()
            if method=='getMe' or response.status_code in (401,403) or any(x in description for x in ('not enough rights','chat not found','bot was kicked','not a member')):
                _verified.pop((self.token,self.expected_id),None)
                raise retry_bot('Bot credentials or destination permission unavailable')
            # Allowlisted reasons only: never expose Telegram payloads or tokens.
            for marker, reason in (
                ('message to be replied not found', 'Reply target no longer exists'),
                ('replied message not found', 'Reply target no longer exists'),
                ('message thread not found', 'Destination topic no longer exists'),
                ('caption is too long', 'Media caption exceeds Telegram limit'),
                ('photo_invalid_dimensions', 'Telegram rejected image dimensions'),
                ('image_process_failed', 'Telegram could not process this image'),
                ('wrong file identifier', 'Telegram rejected media attachment'),
            ):
                if marker in description:
                    raise PermanentFailure(reason)
            raise PermanentFailure('Bot API rejected unsupported request')
        return data.get('result')

    async def verify(self):
        result=await self.request('getMe',{})
        if not isinstance(result,dict) or result.get('is_bot') is not True or result.get('id')!=self.expected_id:
            raise retry_bot('Delivery bot identity does not match configured bot')
        return self

    def receipt(self,result):
        if not isinstance(result,dict) or result.get('from',{}).get('id')!=self.expected_id or result.get('from',{}).get('is_bot') is not True:
            raise DeliveryOutcomeUnknown()
        return SimpleNamespace(id=result.get('message_id'))

    async def send(self,method,payload,files=None):
        """Send once; if Telegram rejects premium (custom) emoji, send again with
        normal emoji. A rejected request delivered nothing, so this is safe."""
        try:
            return await self.request(method,payload,*([files] if files else []),sending=True)
        except PermanentFailure:
            plain=without_custom_emoji(payload)
            if plain is None: raise
            for entry in (files or {}).values(): entry[1].seek(0)
            return await self.request(method,plain,*([files] if files else []),sending=True)

    async def send_poll(self, destination, media, *, reply_to=None, message_thread_id=None):
        """Copy a native poll. Never transfer votes, voters, or guess quiz keys."""
        from signalflex.delivery import IncompleteFailure
        poll = media.poll
        if (getattr(media, 'attached_media', None) or any(a.media for a in poll.answers)
                or poll.subscribers_only or poll.countries_iso2):
            raise IncompleteFailure('This poll contains unsupported media or voting restrictions')
        payload = {
            'chat_id': destination, 'question': poll.question.text,
            'question_entities': bot_entities(poll.question.entities),
            'options': [{'text': a.text.text, 'text_entities': bot_entities(a.text.entities)} for a in poll.answers],
            'is_anonymous': not poll.public_voters, 'type': 'quiz' if poll.quiz else 'regular',
            'is_closed': bool(poll.closed), 'allows_multiple_answers': bool(poll.multiple_choice),
            'allows_revoting': not poll.revoting_disabled, 'shuffle_options': bool(poll.shuffle_answers),
            'allow_adding_options': bool(poll.open_answers), 'hide_results_until_closes': bool(poll.hide_results_until_close),
        }
        if poll.quiz:
            correct = {r.option for r in media.results.results or [] if r.correct}
            keys = [i for i, a in enumerate(poll.answers) if a.option in correct]
            if not keys or len(keys) != len(correct) or getattr(media.results, 'solution_media', None):
                raise IncompleteFailure('Quiz answer key or explanation unavailable for faithful copy')
            payload['correct_option_ids'] = keys
            if media.results.solution:
                payload.update(explanation=media.results.solution,
                               explanation_entities=bot_entities(media.results.solution_entities or []))
        if poll.close_date and not poll.closed:
            closes = int(poll.close_date.timestamp())
            if closes < time.time() + 5:
                payload['is_closed'] = True
            else:
                payload['close_date'] = closes
        if message_thread_id is not None:
            payload['message_thread_id'] = message_thread_id
        if reply_to is not None:
            payload['reply_parameters'] = {'message_id': reply_to, 'allow_sending_without_reply': True}
        return self.receipt(await self.send('sendPoll', payload))

    async def send_sticker(self,destination,path,*,reply_to=None,message_thread_id=None,allow_missing_reply=False,**kwargs):
        payload={'chat_id':str(destination),'sticker':'attach://file0'}
        if message_thread_id is not None:payload['message_thread_id']=message_thread_id
        if reply_to is not None:
            payload['reply_parameters']=json.dumps({'message_id':reply_to,'allow_sending_without_reply':bool(allow_missing_reply)})
        with open(path,'rb') as handle:
            files={'file0':(Path(path).name,handle,'application/octet-stream')}
            return self.receipt(await self.request('sendSticker',payload,files,sending=True))

    async def send_message(self,destination,text,*,formatting_entities,reply_to=None,message_thread_id=None,allow_missing_reply=False,**kwargs):
        payload={'chat_id':destination,'text':text,'entities':bot_entities(formatting_entities),'link_preview_options':{'is_disabled':True}}
        if message_thread_id is not None:payload['message_thread_id']=message_thread_id
        if reply_to is not None:
            payload['reply_parameters']={'message_id':reply_to,'allow_sending_without_reply':bool(allow_missing_reply)}
        return self.receipt(await self.send('sendMessage',payload))

    async def send_file(self,destination,media,*,caption,formatting_entities,reply_to=None,message_thread_id=None,
                        as_photo=False,allow_missing_reply=False,media_types=None,**kwargs):
        reply = {'reply_parameters':json.dumps({'message_id':reply_to,'allow_sending_without_reply':bool(allow_missing_reply)})} if reply_to is not None else {}
        if message_thread_id is not None:reply['message_thread_id']=message_thread_id
        album=isinstance(media,list)
        paths=media if album else [media]
        captions=caption if album else [caption]
        entities=formatting_entities if album else [formatting_entities]
        if media_types is None:
            media_types = ['photo' if as_photo else 'document'] * len(paths)
        methods = {'animation':'sendAnimation', 'video':'sendVideo', 'voice':'sendVoice',
                   'audio':'sendAudio', 'photo':'sendPhoto', 'document':'sendDocument'}
        if len(media_types) != len(paths) or not paths or any(k not in methods for k in media_types):
            raise PermanentFailure('Invalid attachment plan')
        kinds = ['document' if k == 'photo' and Path(p).stat().st_size > PHOTO_LIMIT_BYTES else k
                 for k, p in zip(media_types, paths)]
        # Telegram accepts mixed photos and videos, audio-only or document-only albums.
        # Preserve every selected file as a document for other album combinations.
        if len(paths)>1 and not (set(kinds) <= {'photo','video'} or set(kinds) == {'audio'}):
            kinds = ['document'] * len(paths)
        with ExitStack() as stack:
            files={f'file{i}':(Path(path).name,stack.enter_context(open(path,'rb')),'application/octet-stream') for i,path in enumerate(paths)}
            if album and len(paths)>1:
                inputs=[{'type':kind,'media':f'attach://file{i}','caption':captions[i],
                    'caption_entities':bot_entities(entities[i]),
                    **({'disable_content_type_detection':True} if kind=='document' else {})}
                    for i,kind in enumerate(kinds)]
                result=await self.send('sendMediaGroup',{'chat_id':str(destination),'media':json.dumps(inputs),**reply},files)
                if not isinstance(result,list): raise DeliveryOutcomeUnknown()
                receipts=[]
                for item in result:
                    try:
                        receipts.append(self.receipt(item))
                    except DeliveryOutcomeUnknown:
                        raise DeliveryOutcomeUnknown([r.id for r in receipts if isinstance(r.id,int) and r.id>0]) from None
                return receipts
            kind = kinds[0]
            payload={'chat_id':str(destination),kind:'attach://file0','caption':captions[0],
                'caption_entities':json.dumps(bot_entities(entities[0])),**reply}
            if kind == 'document':
                payload['disable_content_type_detection']='true'
            receipt=self.receipt(await self.send(methods[kind],payload,files))
            return [receipt] if album else receipt


async def verified_bot(pool,*,refresh=False):
    from signalflex.delivery_bot import delivery_bot_configuration
    config=await delivery_bot_configuration(pool)
    if not config or not config.get('token') or not config.get('id'):
        raise retry_bot('Delivery bot is not configured')
    sender=BotSender(config['token'],int(config['id']))
    key=(sender.token,sender.expected_id)
    # Every send response is itself checked against the expected bot identity
    # (receipt()), so a fresh getMe is only needed every few minutes, after a
    # token change, or after Telegram rejected the bot's credentials.
    remaining = _verified.get(key, 0) - time.monotonic()
    if not refresh and remaining > 0:
        sender.identity_age = max(0, int(VERIFY_TTL_SECONDS - remaining))
        return sender
    await sender.verify()
    sender.identity_age = 0
    _verified.clear()
    _verified[key]=time.monotonic()+VERIFY_TTL_SECONDS
    return sender


# Signals arrive minutes or hours apart, longer than any keep-alive or identity
# cache. Refresh at 40 s, within our 55 s local expiry. Telegram can
# still close the socket sooner. No extra checks while paused.
WARM_INTERVAL_SECONDS=40


async def keep_warm(pool,active):
    while True:
        if not active():
            # Forwarding is initially inactive while the owner runtime starts.
            # Avoid leaving it cold for an entire tick after enabling it.
            await asyncio.sleep(min(1, WARM_INTERVAL_SECONDS))
            continue
        try:
            await verified_bot(pool,refresh=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass  # The next send verifies again and reports any real problem.
        await asyncio.sleep(WARM_INTERVAL_SECONDS)


async def configured_thread(pool):
    value=await pool.fetchval("SELECT value FROM app_settings WHERE key='destination_thread_id'")
    if value is None:return None
    try:
        thread=int(value)
        if thread<=0:raise ValueError()
        return thread
    except (ValueError,TypeError):
        raise PermanentFailure('Invalid destination topic configuration') from None
