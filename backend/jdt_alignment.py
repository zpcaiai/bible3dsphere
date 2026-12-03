"""Validate real provider character alignment. This is not phoneme/viseme output."""
import base64
import binascii
import hashlib
import math

MAX_AUDIO_BYTES = 8 * 1024 * 1024


def parse_timed_audio(payload):
    if not isinstance(payload, dict):
        raise ValueError('invalid timing response')
    encoded = payload.get('audio_base64')
    if not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_AUDIO_BYTES + 2) // 3):
        raise ValueError('invalid audio size')
    try:
        audio = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError('invalid audio encoding') from None
    if not 64 <= len(audio) <= MAX_AUDIO_BYTES:
        raise ValueError('invalid audio size')
    # Keep provider normalization explicit; do not invent phoneme timings from text.
    normalized = payload.get('normalized_alignment')
    original = payload.get('alignment')
    timing = parse_alignment(normalized or original,
                             'PROVIDER_NORMALIZED' if normalized else 'PROVIDER_ORIGINAL')
    original_timing = parse_alignment(original, 'PROVIDER_ORIGINAL') if original is not None else None
    return {'audioBase64': encoded, 'contentType': 'audio/mpeg',
            'audioSha256': hashlib.sha256(audio).hexdigest(),
            'timing': timing, 'originalTiming': original_timing}


def parse_alignment(alignment, normalization):
    """Validate one provider-supplied array set; do not infer another alphabet."""
    if not isinstance(alignment, dict):
        raise ValueError('timing unavailable')
    characters = alignment.get('characters')
    starts = alignment.get('character_start_times_seconds')
    ends = alignment.get('character_end_times_seconds')
    if not all(isinstance(x, list) for x in [characters, starts, ends]):
        raise ValueError('invalid timing arrays')
    if not 1 <= len(characters) <= 16000 or len(starts) != len(characters) or len(ends) != len(characters):
        raise ValueError('invalid timing count')
    prior_start = prior_end = 0.0
    for char, start, end in zip(characters, starts, ends):
        if not isinstance(char, str) or not 1 <= len(char) <= 8:
            raise ValueError('invalid character')
        if any(type(x) not in (int, float) or not math.isfinite(x) for x in (start, end)):
            raise ValueError('invalid timing number')
        if not 0 <= start <= end <= 600 or start < prior_start or end < prior_end:
            raise ValueError('invalid timing order')
        prior_start, prior_end = start, end
    return {'kind': 'PROVIDER_CHARACTER_ALIGNMENT', 'phonemeVisemes': False,
            'characters': characters, 'starts': starts, 'ends': ends,
            'normalization': normalization}
