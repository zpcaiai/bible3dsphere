"""Offline inventory of exact cached native images, never a source acceptance gate."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
import uuid

if __package__:
    from .audit_btps_checkout import OBSERVER_SHA256, load_owned_observer
else:
    from audit_btps_checkout import OBSERVER_SHA256, load_owned_observer

IMAGES = {
    'sha256:cc0408abd84a3a3e33668170ce9018d8a562ce0d17b386a516c17e2f05ca81a9': '/usr/bin/python3',
    'sha256:48509526a6dec75c8a7110fe74a55d280c4e47d9446cb0d45069c5685e24c85b': '/usr/local/bin/python3',
}
MODULES = ('pytest', 'pytest_cov', 'fastapi', 'psycopg2', 'httpx', 'uvicorn',
           'pydantic', 'yaml', 'jsonschema', 'slowapi', 'bcrypt')
DAEMON_INFO_FORMAT = '{"id":{{json .ID}},"os":{{json .OSType}},"security_options":{{json .SecurityOptions}}}'
PROGRAM = (
    'import sys,sysconfig,os,importlib.util,json;'
    "paths=[sysconfig.get_path('purelib'),'/usr/lib/python3/dist-packages'];"
    'sys.path.extend(p for p in paths if p not in sys.path);'
    f'names={list(MODULES)!r};'
    "print(json.dumps({'pid':os.getpid(),'uid':os.getuid(),'python':sys.version,"
    "'paths':paths,'modules':{n:bool(importlib.util.find_spec(n)) for n in names}}))"
)


def confirmed_missing(code: int, output: str, name: str) -> bool:
    """An unavailable daemon or denied inspection cannot establish absence."""
    if type(code) is not int or code == 0 or not name or not isinstance(output, str):
        return False
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    expected = {
        f'Error response from daemon: No such container: {name}',
        f'Error: No such object: {name}',
        f'Error response from daemon: No such object: {name}',
    }
    return bool(lines) and lines[-1] in expected and lines[:-1] in ([], ['[]'])


def inspect_image(command, image: str) -> dict:
    """Observe the exact cached image without allocating a container."""
    code, output = command(['image', 'inspect', image], check=False)
    observation = {'image': image, 'exit_code': code, 'status': 'INCONCLUSIVE'}
    if type(code) is not int:
        return observation
    if code != 0:
        missing = f'Error response from daemon: No such image: {image}'
        if code == 1 and output.strip().splitlines() in ([missing], ['[]', missing]):
            observation['status'] = 'MISSING'
        return observation

    try:
        rows = json.loads(output)
    except json.JSONDecodeError:
        return observation
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return observation
    meta = rows[0]
    config, architecture = meta.get('Config'), meta.get('Architecture')
    if (meta.get('Id') != image or meta.get('Os') != 'linux'
            or not isinstance(architecture, str) or not architecture.strip()
            or not isinstance(config, dict) or config.get('Volumes') not in (None, {})):
        observation['status'] = 'REJECTED_POLICY'
        return observation
    observation.update(status='ADMITTED', architecture=architecture)
    return observation


def inspect_daemon(command) -> dict:
    """Project the daemon identity and explicit rootless metadata without effects."""
    code, output = command(['info', '--format', DAEMON_INFO_FORMAT], check=False)
    if type(code) is not int or code != 0 or not isinstance(output, str):
        return {'status': 'INCONCLUSIVE'}
    try:
        info = json.loads(output)
    except json.JSONDecodeError:
        return {'status': 'INCONCLUSIVE'}
    if not isinstance(info, dict) or set(info) != {'id', 'os', 'security_options'}:
        return {'status': 'INCONCLUSIVE'}
    daemon_id, os_type, options = info['id'], info['os'], info['security_options']
    if (not isinstance(daemon_id, str) or not daemon_id or any(c.isspace() for c in daemon_id)
            or not isinstance(os_type, str) or not os_type
            or not isinstance(options, list) or any(not isinstance(item, str) for item in options)):
        return {'status': 'INCONCLUSIVE'}
    rootless = 'name=rootless' in options
    if os_type != 'linux':
        status = 'LINUX_REQUIRED'
    elif not rootless:
        status = 'ROOTLESS_REQUIRED'
    else:
        status = 'ADMITTED'
    return {'id': daemon_id, 'os': os_type, 'rootless': rootless, 'status': status}


def require_probe_daemon(expected: dict, observed: dict) -> None:
    if observed['status'] == 'INCONCLUSIVE' or observed != expected:
        raise RuntimeError('DAEMON_CHANGED_KEEP_FENCE')
    if observed['status'] != 'ADMITTED':
        raise RuntimeError('LINUX_ROOTLESS_DAEMON_REQUIRED')


def release_fence(code: int, output: str, name: str, fence: Path) -> None:
    if not confirmed_missing(code, output, name):
        raise RuntimeError('UNKNOWN_INSPECTION_KEEP_FENCE')
    fence.unlink()


def require_unfenced(fence: Path) -> None:
    if fence.exists():
        raise RuntimeError('EXISTING_PROCESS_FENCE_KEEP')


def validate_owned(data: dict, image: str, name: str, owner: str) -> None:
    if image not in IMAGES or data.get('Image') != image or data.get('Name') != '/'+name:
        raise ValueError('CONTAINER_IDENTITY_MISMATCH')
    config, host = data['Config'], data['HostConfig']
    if config['Labels'].get('uk.holiness.btps.locality') != owner:
        raise ValueError('CONTAINER_OWNER_MISMATCH')
    if (config.get('Entrypoint') != [IMAGES[image]]
            or config.get('Cmd') != ['-I', '-S', '-B', '-c', PROGRAM]
            or config.get('WorkingDir') != '/tmp'):
        raise ValueError('CONTAINER_PROGRAM_MISMATCH')
    if not (
        config['User'] == '65534:65534' and host['ReadonlyRootfs']
        and host['NetworkMode'] == 'none' and not host['Privileged']
        and host['CapDrop'] == ['ALL'] and host['SecurityOpt'] == ['no-new-privileges:true']
        and not host['Binds'] and not host['PortBindings'] and not host.get('Devices')
        and not host.get('DeviceRequests') and host['Memory'] == 536870912
        and host['NanoCpus'] == 1000000000 and host['PidsLimit'] == 64
        and all(m['Type'] == 'tmpfs' for m in data['Mounts'])
    ):
        raise ValueError('CONTAINER_POLICY_MISMATCH')


def validate_probe(value: dict) -> list[str]:
    if (type(value.get('pid')) is not int or value['pid'] <= 0
            or type(value.get('uid')) is not int or value['uid'] != 65534
            or not isinstance(value.get('python'), str)
            or not isinstance(value.get('modules'), dict)
            or set(value['modules']) != set(MODULES)
            or any(type(v) is not bool for v in value['modules'].values())):
        raise ValueError('INVALID_CAPABILITY_OBSERVATION')
    return [name for name in MODULES if not value['modules'][name]]


def reconcile_container(command, check_daemon, image: str, name: str, owner: str, fence: Path) -> None:
    """Transport errors propagate; only an exact owned resource may be removed."""
    check_daemon()
    code, text = command(['container', 'inspect', name], check=False)
    if code == 0:
        data = json.loads(text)[0]
        validate_owned(data, image, name, owner)
        command(['rm', '--force', data['Id']])
        code, text = command(['container', 'inspect', name], check=False)
    release_fence(code, text, name, fence)


def inventory(output: Path) -> int:
    root = Path(__file__).resolve().parents[1]
    if not output.is_absolute() or output.exists() or output.is_relative_to(root):
        raise ValueError('OUTPUT_MUST_BE_FRESH_ABSOLUTE_OUTSIDE_CHECKOUT')
    if any(p.is_symlink() for p in (output, *output.parents)):
        raise ValueError('SYMLINK_OUTPUT_NOT_ALLOWED')
    if output != output.resolve():
        raise ValueError('NONCANONICAL_OUTPUT_NOT_ALLOWED')
    output.mkdir(mode=0o700)
    elmos = Path('/Users/stephen/DevProjects/AIProjects/elmos')
    coord = elmos/'.ai-progress'
    expected_tools = {
        Path('/Users/stephen/.codex/visualizations/2026/12/03/01a23b3f-d3d3-7ba1-b8c3-c5542e653caa/v110/local-pg17/owned_pg17.py'):
            'b74f790135050835aec89ed407ba504af623117b870df2689d55c65ef26d5e61',
    }
    if any(hashlib.sha256(path.read_bytes()).hexdigest() != digest for path, digest in expected_tools.items()):
        raise RuntimeError('HOST_TOOLCHAIN_DRIFT')
    observe_owned_phase = load_owned_observer()
    sys.path.insert(0, str(elmos/'tools/elmos-vcdk'))
    from vcdk.slice_hard_constraints import check_host_resource_admission
    base = Path('/Users/stephen/.codex/visualizations/2026/12/03/01a23b3f-d3d3-7ba1-b8c3-c5542e653caa/v110')
    sys.path.insert(0, str(base/'local-pg17'))
    from owned_pg17 import durable
    fence = base/'native-locality/probe-resource-fence.json'
    process_fence = base/'native-process-fence.json'
    locks = []
    record = {'status': 'NOT_RUN', 'phases': [], 'images': [], 'source_acceptance': 'NOT_RUN',
              'observer_sha256': OBSERVER_SHA256,
              'tests_ran': 0, 'certification': 'NOT_CERTIFIED',
              'program_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    name = None
    image = None
    owner = uuid.uuid4().hex
    daemon = []

    def admission():
        rows = [check_host_resource_admission(Path('/')), check_host_resource_admission(output)]
        record.setdefault('admissions', []).append(rows)
        if any(r['status'] != 'PASS' for r in rows):
            raise RuntimeError('FRESH_RESOURCE_ADMISSION_DENIED')

    def command(args, check=True, *, absent_endpoint=False):
        require_unfenced(process_fence)
        log = output/('cli-'+str(len(record['phases']))+'.log')
        target = daemon
        if absent_endpoint:
            if args != ['container', 'inspect', name] or (output/'absent.sock').exists():
                raise ValueError('INVALID_NEGATIVE_OBSERVATION')
            target = ['--host', 'unix://'+str(output/'absent.sock')]

        def started(row):
            durable(process_fence, {'owner': owner, 'owned_groups': [row['pid']],
                                    'receipt': str(output/'receipt.json')})
        row = observe_owned_phase(['/Users/stephen/.local/bin/docker', *target, *args], log,
                                  cwd=output, env={'HOME': os.environ['HOME'], 'PATH': os.environ['PATH']},
                                  phase_seconds=30, cleanup_seconds=10, log_bytes=1000000,
                                  on_started=started)
        row.update(log=str(log), sha256=hashlib.sha256(log.read_bytes()).hexdigest())
        record['phases'].append(row)
        durable(output/'receipt.json', record)
        if row['cleanup'] != 'CONFIRMED_ABSENT':
            raise RuntimeError('PROCESS_RECONCILIATION_REQUIRED')
        if json.loads(process_fence.read_bytes())['owner'] != owner:
            raise RuntimeError('PROCESS_FENCE_OWNER_CHANGED')
        process_fence.unlink()
        if row['timedOut'] or row['logBudgetExceeded'] or (check and row['exitCode'] != 0):
            raise RuntimeError('DOCKER_COMMAND_INCONCLUSIVE')
        return row['exitCode'], log.read_text()

    def check_daemon():
        require_probe_daemon(record['daemon_admission'], inspect_daemon(command))

    try:
        for filename, mode in [('disk-capacity-cleanup.lock', fcntl.LOCK_SH), ('btps-r1-native.lock', fcntl.LOCK_EX)]:
            fd = os.open(coord/filename, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            locks.append(fd)
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
        if any(p.exists() for p in (fence, process_fence, base/'local-pg17/resource-reconciliation-fence.json',
                                   base/'startup-seed/database-reconciliation-fence.json')):
            raise RuntimeError('EXISTING_RECONCILIATION_FENCE')
        admission()
        _, text = command(['context', 'show'])
        _, text = command(['context', 'inspect', text.strip()])
        endpoint = json.loads(text)[0]['Endpoints']['docker']['Host']
        if not endpoint.startswith('unix:///'):
            raise ValueError('LOCAL_UNIX_DAEMON_REQUIRED')
        daemon[:] = ['--host', endpoint]
        record['daemon_endpoint'] = endpoint
        record['daemon_admission'] = inspect_daemon(command)
        if record['daemon_admission']['status'] == 'INCONCLUSIVE':
            raise RuntimeError('DAEMON_ID_UNAVAILABLE')
        record['daemon_id'] = record['daemon_admission']['id']
        image_admission = [inspect_image(command, image) for image in IMAGES]
        record['image_admission'] = image_admission
        check_daemon()
        if any(row['status'] != 'ADMITTED' for row in image_admission):
            raise RuntimeError('IMAGE_ADMISSION_DENIED')
        for admitted in image_admission:
            image = admitted['image']
            python = IMAGES[image]
            admission()
            check_daemon()
            name = 'btps-locality-probe-'+uuid.uuid4().hex
            durable(fence, {'owner': owner, 'name': name, 'image': image,
                            'daemon': endpoint, 'receipt': str(output/'receipt.json')})
            command(['create', '--pull=never', '--name', name, '--label', 'uk.holiness.btps.locality='+owner,
                     '--network=none', '--read-only', '--user=65534:65534', '--cap-drop=ALL',
                     '--security-opt=no-new-privileges:true', '--pids-limit=64', '--memory=512m', '--cpus=1',
                     '--tmpfs', '/tmp:rw,nosuid,nodev,size=64m', '--workdir=/tmp', '--entrypoint', python,
                     image, '-I', '-S', '-B', '-c', PROGRAM])
            _, text = command(['container', 'inspect', name])
            validate_owned(json.loads(text)[0], image, name, owner)
            before = hashlib.sha256(fence.read_bytes()).hexdigest()
            code, text = command(['container', 'inspect', name], check=False, absent_endpoint=True)
            try:
                release_fence(code, text, name, fence)
            except RuntimeError as denied:
                if str(denied) != 'UNKNOWN_INSPECTION_KEEP_FENCE':
                    raise
            else:
                raise RuntimeError('UNKNOWN_OBSERVATION_CLEARED_FENCE')
            if hashlib.sha256(fence.read_bytes()).hexdigest() != before:
                raise RuntimeError('UNKNOWN_OBSERVATION_CHANGED_FENCE')
            check_daemon()
            _, text = command(['container', 'inspect', name])
            validate_owned(json.loads(text)[0], image, name, owner)
            record.setdefault('negative_controls', []).append({
                'resource_still_exists': True, 'fence_sha256': before,
                'unknown_endpoint_exit_code': code, 'source_acceptance': 'NOT_RUN',
            })
            check_daemon()
            code, text = command(['start', '--attach', name], check=False)
            value = json.loads(text) if code == 0 else {'probe': 'UNAVAILABLE', 'exit_code': code}
            missing = validate_probe(value) if code == 0 else list(MODULES)
            record['images'].append({'image': image, 'architecture': admitted['architecture'],
                                      'observation': value, 'missing_modules': missing,
                                      'capability_only': True, 'source_acceptance': 'NOT_RUN'})
            _, text = command(['container', 'inspect', name])
            validate_owned(json.loads(text)[0], image, name, owner)
            check_daemon()
            command(['rm', name])
            code, text = command(['container', 'inspect', name], check=False)
            release_fence(code, text, name, fence)
            name = None
        record['status'] = 'INVENTORIED_ONLY_SOURCE_ACCEPTANCE_NOT_RUN'
    except BaseException as error:
        record.update(status='FAILED_OR_NOT_RUN', error_type=type(error).__name__)
    finally:
        cleanup = 'CONFIRMED_ABSENT'
        if name is not None:
            try:
                reconcile_container(command, check_daemon, image, name, owner, fence)
            except BaseException as error:
                cleanup = 'BLOCKED_RECONCILIATION'
                record.update(status='BLOCKED_RECONCILIATION', cleanup_error=type(error).__name__,
                              owner='Native resource operator',
                              unlock_condition='Inspect exact daemon/name/image/owner and reconcile actual absence; retain fence until confirmed')
        if process_fence.exists():
            cleanup = 'BLOCKED_RECONCILIATION'
            record.update(status='BLOCKED_RECONCILIATION', owner='Native resource operator',
                          unlock_condition='Reconcile the exact recorded process group; preserve its fence until absence is observed')
        record['owned_cleanup'] = cleanup
        durable(output/'receipt.json', record)
        for fd in reversed(locks):
            os.close(fd)
    print(json.dumps({'receipt': str(output/'receipt.json'), 'status': record['status'],
                      'source_acceptance': 'NOT_RUN', 'owned_cleanup': record['owned_cleanup']}))
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='Fresh absolute evidence directory outside checkout')
    return inventory(parser.parse_args().output)


if __name__ == '__main__':
    raise SystemExit(main())
