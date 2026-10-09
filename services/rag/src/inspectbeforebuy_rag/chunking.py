import hashlib
import uuid

CHUNK_CONFIG = {'version': 'section_wordpiece_v1', 'target_body_tokens': 180,
                'overlap_tokens': 30, 'max_input_tokens': 256}


def model_input(section: dict, text: str) -> str:
    return f"{section['document_title']}\n{section['heading']}\n{text}"


def chunk_sections(sections: list, tokenizer, corpus_hash: str) -> list:
    chunks = []
    for section in sections:
        text = section['text']
        offsets = tokenizer(text, add_special_tokens=False, return_offsets_mapping=True,
                            truncation=False, verbose=False)['offset_mapping']
        start = 0
        while start < len(offsets):
            end = min(start + CHUNK_CONFIG['target_body_tokens'], len(offsets))
            left = 0 if start == 0 else offsets[start][0]
            while end > start:
                right = len(text) if end == len(offsets) else offsets[end - 1][1]
                encoded = model_input(section, text[left:right])
                count = len(tokenizer(encoded, truncation=False)['input_ids'])
                if count <= CHUNK_CONFIG['max_input_tokens']:
                    break
                end -= 1
            if end <= start + CHUNK_CONFIG['overlap_tokens'] and end < len(offsets):
                raise ValueError(f"heading leaves too little token budget: {section['section_id']}")
            identity = f"{corpus_hash}:{CHUNK_CONFIG['version']}:{section['section_id']}:{left}:{right}"
            chunks.append({k: v for k, v in section.items() if k not in ('text', 'text_sha256')} | {
                'chunk_id': str(uuid.uuid5(uuid.NAMESPACE_URL, identity)), 'text': text[left:right],
                'model_input': encoded, 'char_start': left, 'char_end': right, 'input_tokens': count,
                'text_sha256': hashlib.sha256(text[left:right].encode()).hexdigest(),
                'corpus_hash': corpus_hash, 'chunking_version': CHUNK_CONFIG['version']})
            if end == len(offsets):
                break
            start = end - CHUNK_CONFIG['overlap_tokens']
    return chunks
