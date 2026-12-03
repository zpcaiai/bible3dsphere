"""Read-only deployment preflight. Configuration is not runtime acceptance.

Run with PYTHONPATH=backend python -m scripts.check_xiaodi_services.
Use --offline to inspect local configuration without contacting providers.
No synthesis, voice creation, upgrades, deployment or secret output.
"""
import argparse
import json
import os
from pathlib import Path

import httpx
import jdt
from core.config import settings
from jdt_speech import voice_profile, voice_ready, profile_digest
from jdt_avatar import runtime_config as avatar_runtime


def _get(client, path, key):
    try:
        response = client.get('https://api.elevenlabs.io' + path, headers={'xi-api-key':key})
        if response.status_code != 200:
            return {'state':'HTTP_ERROR','httpStatus':response.status_code}, None
        if len(response.content) > 2 * 1024 * 1024:
            return {'state':'INVALID_RESPONSE'}, None
        data = response.json()
        if not isinstance(data, dict):
            return {'state':'INVALID_RESPONSE'}, None
        return {'state':'OBSERVED','httpStatus':200}, data
    except (httpx.HTTPError, ValueError):
        return {'state':'REQUEST_FAILED'}, None


def check_services(*, client=None, environ=None, offline=False):
    env = os.environ if environ is None else environ
    profile = voice_profile()
    report = {'schema':'xiaodi-service-preflight/v1', 'readOnly':True,
              'configurationIsAcceptance':False, 'chatConfigured':jdt.configured(),
              'voice':{'configured':voice_ready(),'profile':profile,'voiceProfileSha256':profile_digest(),'exclusiveRightsVerified':False},
              'precision':{'current':'PROVIDER_CHARACTER_ALIGNMENT_AND_AUDIO_ENERGY',
                           'phonemeVisemesImplemented':False,'azureCredentialsPresent':bool(env.get('SPEECH_KEY') and env.get('SPEECH_REGION')),
                           'azurePipelineIntegrated':False,'sameAudioAvatarIntegrated':True},
              'uploadSttConfigured':bool(settings.deepgram_api_key),
              'searchConfigured':bool(env.get('TAVILY_API_KEY'))}
    for name, fields in [('livekit',['LIVEKIT_URL','LIVEKIT_API_KEY','LIVEKIT_API_SECRET']),
                         ('metaPerson',['DIGITAL_HUMAN_METAPERSON_CLIENT_ID','DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET','DIGITAL_HUMAN_LIVESPEAK_EMBED_URL'])]:
        missing = [field for field in fields if not env.get(field,'').strip()]
        report[name] = {'configured':not missing,'missing':missing,'remoteRuntimeAcceptance':'NOT_RUN'}
    report['livekit']['workerReadyFlag'] = env.get('DIGITAL_HUMAN_LIVEKIT_AGENT_READY','').lower() in {'1','true','yes'}
    report['livekit']['turnPolicy'] = 'HALF_DUPLEX'
    avatar = avatar_runtime(environ=env)
    report['precision']['avatar'] = {key:avatar[key] for key in ['configured','state','mode','runtimeVerified','lipSyncKind','phonemeVisemes']}
    if offline:
        report['account'] = {'state':'NOT_CHECKED_OFFLINE'}
        report['voice']['accessCheck'] = {'state':'NOT_CHECKED_OFFLINE'}
        return report
    if not settings.elevenlabs_api_key:
        report['account'] = {'state':'UNCONFIGURED'}
        return report
    owned = client is None
    client = client or httpx.Client(timeout=12,follow_redirects=False)
    try:
        status, subscription = _get(client,'/v1/user/subscription',settings.elevenlabs_api_key)
        report['account'] = status
        if subscription is not None:
            # Deliberately exclude invoices, billing identity, spend and provider payloads.
            report['account'].update({k:subscription.get(k) for k in ['tier','status','voice_slots_used','voice_limit','can_use_instant_voice_cloning','can_use_professional_voice_cloning']})
        status, data = _get(client,'/v1/voices',settings.elevenlabs_api_key)
        report['voice']['accessCheck'] = status
        if data is not None and isinstance(data.get('voices'),list):
            match = next((voice for voice in data['voices'] if isinstance(voice,dict) and voice.get('voice_id')==profile['voiceId']),None)
            report['voice']['accessible'] = match is not None
            report['voice']['observedCategory'] = match.get('category') if match else None
            report['voice']['availableCount'] = len(data['voices'])
    finally:
        if owned:client.close()
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--offline',action='store_true',help='Local configuration only; no provider calls or access validation')
    parser.add_argument('--output',type=Path,help='Optional report path; no secrets are emitted')
    args=parser.parse_args()
    text=json.dumps(check_services(offline=args.offline),ensure_ascii=False,indent=2)+'\n'
    if args.output:args.output.write_text(text)
    print(text,end='')


if __name__=='__main__':main()
