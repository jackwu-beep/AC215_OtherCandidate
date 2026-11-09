import re


MESSAGE_STYLE_VERSION = 'concise-v4'

PHRASING = {
    'What maximum battery capacity does the offered phone currently show?':
        "What's the current battery health of this phone?",
    'If you can access it, please attach the Battery Health page showing Maximum Capacity.':
        'Could you send its Battery Health screenshot showing Maximum Capacity, if available?',
    "Please send that unit's Battery Health screenshot showing Maximum Capacity if available.":
        'Could you send that unit’s Battery Health screenshot showing Maximum Capacity, if available?',
    'Please confirm the exact iPhone model and variant for the offered unit.':
        'What exact iPhone model and variant is this?',
    'Please confirm total storage capacity in GB or TB for the offered unit, not available free space.':
        "What's its total storage capacity in GB or TB, not free space?",
    'If you can access the powered-on offered unit, please attach one readable About page showing its model name and total capacity.':
        'If accessible, please send its About page showing the model name and total capacity.',
    'If accessible, please attach the About page showing Carrier Lock.':
        'Please send its About page showing Carrier Lock if available.',
    'If the actual unit is accessible, please attach a clear photo of the relevant surface.':
        'Please send a clear photo of that surface if the actual phone is accessible.',
}


GOAL_MESSAGE_LIMIT = 300


def validate_seller_message(text, *, limit=2000):
    if len(text) > limit:
        raise ValueError('seller_message_text_limit')
    if re.search(r'\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+\b|\bpct\b|```', text, re.I):
        raise ValueError('seller_message_internal_field')
    if re.search(r'(?m)^\s*(?:[-*•]\s|\d+[.)]\s)', text):
        raise ValueError('seller_message_draft_format')
    if re.search(r'\b(?:battery health|storage|carrier unlocked)\s*(?:[≥≤<>]=?|=)', text, re.I):
        raise ValueError('seller_message_draft_format')
    if "Please confirm for the exact unit you'd ship:" in text:
        raise ValueError('seller_message_draft_format')


def polish_seller_message(text, *, item_name=None, sent_before=False, replied_before=False, limit=2000):
    """Wrap questions in a short greeting. ``limit`` caps the final message; purchase-goal drafts pass
    GOAL_MESSAGE_LIMIT and fall back to the bare greeting before the limit is treated as an error."""
    message = _polish(text, item_name=item_name, sent_before=sent_before, replied_before=replied_before, limit=limit)
    if len(message) > limit and item_name and not sent_before:
        message = _polish(text, item_name=None, sent_before=sent_before, replied_before=replied_before, limit=limit)
    validate_seller_message(message, limit=limit)
    return message


def _polish(text, *, item_name, sent_before, replied_before, limit):
    questions = [re.sub(r'^\s*(?:\d+[.)]|[-*•])\s+', '', line).strip() for line in text.splitlines() if line.strip()]
    if not questions:
        return ''
    for source, friendly in PHRASING.items():
        questions = [question.replace(source, friendly) for question in questions]
    item = re.sub(r'\s+', ' ', item_name.replace('_',' ')).strip() if isinstance(item_name, str) else ''
    subject = 'your ' + item if item and len(item) <= (30 if limit < 2000 else 80) else 'this listing'
    followup = sent_before and replied_before
    chinese = len(re.findall(r'[\u4e00-\u9fff]', ' '.join(questions))) >= 8
    if chinese:
        opening = '谢谢。' if followup else '你好，'
    elif followup:
        opening = 'Thanks.'
    elif sent_before or not item:
        opening = 'Hi,'
    else:
        opening = "Hi, I'm interested in " + subject + '.'
    body = ' '.join(questions)
    message = opening + ('' if chinese else ' ') + body
    if not followup:
        message += ' 谢谢。' if chinese else ' Thanks.'
    return message
