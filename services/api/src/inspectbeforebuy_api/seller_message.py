import re


MESSAGE_STYLE_VERSION = 'friendly-v1'

PHRASING = {
    'What maximum battery capacity does the offered phone currently show?':
        "Could you please let me know the phone's current battery health percentage?",
    'If you can access it, please attach the Battery Health page showing Maximum Capacity.':
        "If you're able to access it, would you mind sharing a photo or screenshot of the Battery Health page showing Maximum Capacity?",
    'Please confirm the exact iPhone model and variant for the offered unit.':
        'Could you please confirm the exact iPhone model and variant of the phone for sale?',
    'Please confirm total storage capacity in GB or TB for the offered unit, not available free space.':
        'Could you please confirm its total storage capacity in GB or TB, rather than available free space?',
    'If you can access the powered-on offered unit, please attach one readable About page showing its model name and total capacity.':
        "If you're able to access the powered-on phone for sale, would you mind sharing one readable photo or screenshot of its About page showing the model name and total capacity?",
    'If accessible, please attach the About page showing Carrier Lock.':
        "If you're able to access it, would you mind sharing the About page showing Carrier Lock?",
    'If the actual unit is accessible, please attach a clear photo of the relevant surface.':
        "If the actual phone is accessible, would you mind sharing a clear photo of the relevant surface?",
}


def polish_seller_message(text, *, item_name=None, sent_before=False, replied_before=False):
    questions = [re.sub(r'^\s*\d+[.)]\s+', '', line).strip() for line in text.splitlines() if line.strip()]
    if not questions:
        return ''
    for source, friendly in PHRASING.items():
        questions = [question.replace(source, friendly) for question in questions]
    item = re.sub(r'\s+', ' ', item_name).strip() if isinstance(item_name, str) else ''
    subject = 'your ' + item if item and len(item) <= 80 else 'this listing'
    count = 'a quick question' if len(questions) == 1 else 'a few questions'
    if sent_before and replied_before:
        opening = 'Hi again! Thanks for your reply. I have ' + count + ' to clarify before deciding.'
    elif sent_before:
        opening = 'Hi! I wanted to follow up on my earlier question about ' + subject + '.'
    else:
        opening = "Hi! I'm interested in " + subject + ' and had ' + count + ' before deciding.'
    body = questions[0] if len(questions) == 1 else '\n'.join('- ' + question for question in questions)
    message = opening + '\n\n' + body + '\n\nThanks so much for your help!'
    if len(message) > 2000:
        raise ValueError('seller_message_text_limit')
    return message
