"""Prepare an isolated, secret-free LiveKit worker context; never deploy it."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

ROOT=Path(__file__).resolve().parents[2]
FILES={
    'Dockerfile.livekit-agent':'Dockerfile',
    'backend/digital_human/agent_worker.py':'backend/digital_human/agent_worker.py',
    'backend/digital_human/__init__.py':'backend/digital_human/__init__.py',
    'backend/digital_human/requirements-agent.txt':'backend/digital_human/requirements-agent.txt',
}


def prepare(output):
    output=Path(output).absolute()
    # Exclusive mkdir prevents overwriting another task's bundle or deployment config.
    output.mkdir(parents=True,exist_ok=False)
    try:
        manifest={'purpose':'xiaodi-transcription-worker','deployed':False,'files':[]}
        for source,target in FILES.items():
            original=ROOT/source
            if original.is_symlink() or not original.is_file():
                raise ValueError('Worker source must be a regular checked source file')
            destination=output/target;destination.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(original,destination)
            digest=hashlib.sha256(destination.read_bytes()).hexdigest()
            manifest['files'].append({'source':source,'target':target,'sha256':digest})
        # LiveKit discovers Python projects from a root dependency entrypoint,
        # even when the Dockerfile installs the isolated nested requirements.
        # The CLI scans this file for livekit-agents without following -r. Copy
        # the same source bytes so there is still only one dependency authority.
        entrypoint = output / 'requirements.txt'
        shutil.copyfile(output / 'backend/digital_human/requirements-agent.txt', entrypoint)
        manifest['dependencyEntrypoint'] = {
            'path': 'requirements.txt',
            'sha256': hashlib.sha256(entrypoint.read_bytes()).hexdigest(),
        }
        (output/'.dockerignore').write_text('.env\n.env.*\n*.pem\n*.key\n__pycache__\n*.pyc\nlivekit.toml\nworker-bundle.json\n')
        (output/'worker-bundle.json').write_text(json.dumps(manifest,indent=2)+'\n')
        return manifest
    except Exception:
        # Only remove this invocation's exclusively created context on failed assembly.
        shutil.rmtree(output)
        raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    manifest=prepare(args.output)
    print(json.dumps({'output':str(args.output.absolute()),**manifest},indent=2))


if __name__=='__main__':main()
