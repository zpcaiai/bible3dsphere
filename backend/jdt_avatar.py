"""Reviewed Xiaodi assets and server-only LiveSpeak authentication.

raw_stream presents the same generated audio; it never asks the avatar to write
or synthesize another answer. Configuration is not provider runtime acceptance.
"""
import json
import os
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from fastapi import HTTPException

from digital_human.assets import validated_characters
from jdt_speech import profile_digest, voice_profile, voice_ready
from jdt_tools import public_https_url

ORIGIN = 'https://metaperson.avatarsdk.com'
TOKEN_URL = 'https://metaperson-api.avatarsdk.com/o/token/'


def runtime_config(environ=None):
    """Return public, fail-closed configuration; no credentials or bearer token."""
    result = {'configured': False, 'state': 'NOT_CONFIGURED',
              'mode': 'raw_stream', 'runtimeVerified': False,
              'lipSyncKind': 'PROVIDER_AUDIO_DRIVEN', 'phonemeVisemes': False,
              'voiceProfileSha256': profile_digest()}
    env = os.environ if environ is None else environ
    client_id = env.get('DIGITAL_HUMAN_METAPERSON_CLIENT_ID', '').strip()
    secret = env.get('DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET', '').strip()
    embed = env.get('DIGITAL_HUMAN_LIVESPEAK_EMBED_URL', '').strip()
    if not client_id or not secret or not embed or not voice_ready():
        return result
    try:
        parsed = urlsplit(embed)
        allowed = {s.strip() for s in env.get('DIGITAL_HUMAN_LIVESPEAK_ALLOWED_ORIGINS', ORIGIN).split(',')}
        if (parsed.scheme != 'https' or parsed.netloc != 'metaperson.avatarsdk.com'
                or parsed.path != '/livespeak/index.html' or parsed.fragment or ORIGIN not in allowed):
            return {**result, 'state': 'INVALID_PROVIDER_URL'}
        raw = env.get('DIGITAL_HUMAN_ASSET_MANIFEST_JSON', '')
        if len(raw) > 1024 * 1024:
            raise ValueError('manifest too large')
        manifest = json.loads(raw) if raw else {}
        if not isinstance(manifest, dict):
            raise ValueError('invalid manifest')
        asset = validated_characters(manifest).get('jdt')
        if not asset or asset.get('visemeBlendshapes') is not True:
            return {**result, 'state': 'ASSET_REVIEW_REQUIRED'}
        profile = voice_profile()
        if (asset['voiceProvider'] != profile['provider'] or asset['voiceId'] != profile['voiceId']
                or asset['voiceProfileSha256'] != profile_digest()):
            return {**result, 'state': 'VOICE_REVIEW_MISMATCH'}
        if not public_https_url(asset['modelUrl']) or not public_https_url(asset['portraitUrl']):
            return {**result, 'state': 'INVALID_ASSET_URL'}
        # Only presentation settings survive. Strip any chatbot/TTS parameters.
        query = [(k, v) for k, v in parse_qsl(parsed.query) if k in {'framing', 'background'}]
        query.extend([('mode', 'raw_stream'), ('custom_model', '')])
        url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), ''))
        return {**result, 'configured': True, 'state': 'CONFIGURED_NOT_VERIFIED',
                'origin': ORIGIN, 'embedUrl': url,
                'asset': {'modelUrl': asset['modelUrl'], 'modelSha256': asset['modelSha256'],
                          'version': asset['version'], 'reviewState': 'APPROVED',
                          'visemeBlendshapes': True}}
    except (ValueError, TypeError, KeyError):
        return {**result, 'state': 'INVALID_ASSET_MANIFEST'}


async def mint_token(*, expected_voice_digest, client=None):
    config = runtime_config()
    if not config['configured']:
        raise HTTPException(503, '小迪口型播放服务或审核资产尚未配置')
    if expected_voice_digest != config['voiceProfileSha256']:
        raise HTTPException(409, '音色配置已变化，请重新连接口型播放')
    owned = client is None
    client = client or httpx.AsyncClient(timeout=8, follow_redirects=False)
    try:
        response = await client.post(
            TOKEN_URL,
            auth=(os.environ['DIGITAL_HUMAN_METAPERSON_CLIENT_ID'].strip(),
                  os.environ['DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET'].strip()),
            data={'grant_type': 'client_credentials'},
        )
        response.raise_for_status()
        if len(response.content) > 16384:
            raise ValueError('invalid provider response')
        payload = response.json()
        token = payload.get('access_token') if isinstance(payload, dict) else None
        expires = payload.get('expires_in') if isinstance(payload, dict) else None
        if (not isinstance(token, str) or not token.strip() or len(token) > 8192
                or type(expires) is not int or not 1 <= expires <= 36000
                or payload.get('token_type', '').lower() != 'bearer'):
            raise ValueError('invalid temporary credential')
        return {'accessToken': token, 'expiresIn': expires, 'runtime': config}
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        raise HTTPException(503, '小迪口型播放认证失败，已保留文字与普通语音') from None
    finally:
        if owned:
            await client.aclose()
