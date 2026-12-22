"""Read/report slash commands run their real gateway handler for a LOCAL session (and only reads)."""
import asyncio
import json
import os
from http.server import ThreadingHTTPServer
from pathlib import Path
import signal
import subprocess
import threading
import time

import pytest

from tests.gateway.fixtures.local_recovery_probe import Model, child_env, daemon, rpc, websocket


def test_memory_review_verbs_are_local_session_controls():
    from gateway.session_commands import command_verdict

    assert command_verdict('memory', '') == 'read'
    assert command_verdict('memory', 'pending') == 'read'
    for args in ('approve entry-1', 'apply entry-1', 'reject all', 'deny entry-1', 'drop entry-1',
                 'approval on', 'mode off'):
        assert command_verdict('memory', args) == 'control'
    assert command_verdict('memory', 'search user') == 'refused'


@pytest.mark.parametrize(('name', 'arg', 'expected'), [
    ('agent', '', 'read'),
    ('agent', 'status', 'refused'),
    ('agent', '"list"', 'refused'),
    ('agent', 'status "unfinished', 'refused'),
    ('agent', 'use other', 'refused'),
    ('agent', '"use" other', 'refused'),
    ('agent', 'verbose', 'refused'),
    ('agent', 'create other', 'refused'),
    ('agent', 'delete other', 'refused'),
    ('agent', 'webhook https://example.invalid', 'refused'),
    ('room', '', 'read'),
    ('room', 'list', 'refused'),
    ('room', '"show" room-1', 'refused'),
    ('room', 'show room-1 "unfinished', 'refused'),
    ('room', 'create team', 'refused'),
    ('room', '"mirror" room-1', 'refused'),
    ('room', 'unmirror room-1', 'refused'),
    ('room', 'add room-1 other', 'refused'),
    ('room', 'remove room-1 other', 'refused'),
    ('room', 'disband room-1', 'refused'),
    ('room', 'task add room-1 task', 'refused'),
    ('room', 'plan team', 'refused'),
    ('room', 'confirm team', 'refused'),
    ('agent', ' \t ', 'read'),
    ('room', ' \t ', 'read'),
    ('agent', '""', 'refused'),
    ('room', '""', 'refused'),
    ('agent', '"', 'refused'),
    ('room', '"', 'refused'),
    ('agent', 'unknown', 'refused'),
    ('room', 'unknown', 'refused'),
])
def test_agent_and_room_local_reads_admit_only_bare_usage(name, arg, expected):
    from gateway.session_commands import command_verdict

    assert command_verdict(name, arg) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('arg', ['', 'status', '"status"', 'status "unfinished'])
async def test_messaging_agent_status_and_bare_room_handlers_keep_their_replies(arg):
    from types import SimpleNamespace

    from gateway.config import Platform
    from gateway.platforms.base import MessageEvent
    from gateway.session import SessionSource
    from gateway.slash_commands_agent import GatewayAgentCommandsMixin
    from gateway.slash_commands_room import GatewayRoomCommandsMixin

    # Direct messaging dispatch is not evidence of admission through the local RPC boundary.
    source = SessionSource(platform=Platform.TELEGRAM, chat_id='messaging-read', user_id='owner')
    runner = GatewayAgentCommandsMixin()
    runner.config = SimpleNamespace(multiplex_profiles=True)
    runner._source_agent_binding_store = object()
    runner._binding_profile_for_source = lambda _source: None
    runner._profile_name_for_source = lambda _source: 'read-profile'
    reply = await runner._handle_agent_command(MessageEvent(text='/agent ' + arg, source=source))
    if arg:
        assert reply == 'No dynamic binding. Effective profile: `read-profile`.'
    else:
        assert reply.startswith('Usage: /agent ')
    room_reply = await GatewayRoomCommandsMixin()._handle_room_command(MessageEvent(text='/room', source=source))
    assert '/room' in room_reply and 'list' in room_reply and 'show' in room_reply


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['/agent', '/agent ', '/agent \t\n'])
@pytest.mark.parametrize('store_attribute', [False, True], ids=['absent-store', 'none-store'])
async def test_bare_agent_usage_never_constructs_a_binding_store(tmp_path, monkeypatch, text, store_attribute):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from gateway.config import Platform
    from gateway.platforms.base import MessageEvent
    from gateway.session import SessionSource
    from gateway.slash_commands_agent import GatewayAgentCommandsMixin

    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'state'))
    constructor = Mock(side_effect=AssertionError('bare usage must not construct a binding store'))
    monkeypatch.setattr('gateway.source_agent_binding.SourceAgentBindingStore', constructor)
    runner = GatewayAgentCommandsMixin()
    runner.config = SimpleNamespace(multiplex_profiles=True)
    if store_attribute:
        runner._source_agent_binding_store = None
    source = SessionSource(platform=Platform.LOCAL, chat_id='bare-usage', user_id='owner')
    reply = await runner._handle_agent_command(MessageEvent(text=text, source=source))
    assert reply.startswith('Usage: /agent ')
    constructor.assert_not_called()
    assert getattr(runner, '_source_agent_binding_store', None) is None
    assert not (tmp_path / 'state').exists()


def _install_messaging_read_guards(receipt):
    """Child-only guards: keep canonical gateway.run and real handlers, forbid messaging state."""
    from contextlib import ExitStack
    import ipaddress
    import socket
    from unittest.mock import patch

    def local_host(host):
        return host in (None, '', 'localhost') or ipaddress.ip_address(host).is_loopback

    getaddrinfo, connect = socket.getaddrinfo, socket.socket.connect

    def loopback_addresses(host, *args, **kwargs):
        assert local_host(host), 'non-loopback DNS forbidden in the read-command probe'
        return getaddrinfo(host, *args, **kwargs)

    def loopback_connect(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            assert local_host(address[0]), 'non-loopback connection forbidden in the read-command probe'
        return connect(sock, address)

    socket.getaddrinfo = loopback_addresses
    socket.socket.connect = loopback_connect

    from gateway.slash_commands_agent import GatewayAgentCommandsMixin
    from gateway.slash_commands_room import GatewayRoomCommandsMixin

    def record(kind, value):
        with Path(receipt).open('a') as stream:
            stream.write(json.dumps({'kind': kind, 'value': value, 'process': os.getpid()}) + '\n')

    def forbidden(*args, **kwargs):
        record('access', 'binding/profile/room state')
        raise AssertionError('local usage must not access messaging state')

    def guarded(handler):
        async def usage_only(self, event):
            record('handler', event.text)
            assert len((event.text or '').split()) == 1, 'nonempty local command reached messaging handler'
            with ExitStack() as stack:
                for target in ('gateway.source_agent_binding.SourceAgentBindingStore',
                               'hermes_cli.profiles.list_profiles', 'hermes_cli.profiles.read_profile_meta',
                               'gateway.hosted_rooms.list_rooms', 'gateway.hosted_rooms.room_state'):
                    stack.enter_context(patch(target, side_effect=forbidden))
                stack.enter_context(patch.object(self, '_binding_profile_for_source', side_effect=forbidden))
                stack.enter_context(patch.object(self, '_run_room_action', side_effect=forbidden))
                return await handler(self, event)
        return usage_only

    GatewayAgentCommandsMixin._handle_agent_command = guarded(GatewayAgentCommandsMixin._handle_agent_command)
    GatewayRoomCommandsMixin._handle_room_command = guarded(GatewayRoomCommandsMixin._handle_room_command)
    record('installed', 'canonical gateway.run guards')


@pytest.mark.platforms("linux")
def test_local_session_reads_report_this_session_and_refuse_their_write_forms(tmp_path):
    root = Path(__file__).resolve().parents[2]
    home, user, work = tmp_path / 'state', tmp_path / 'user', tmp_path / 'work'
    home.mkdir(mode=0o700)
    user.mkdir()
    work.mkdir()
    # The session's own checkout: /diff must read THIS cwd, not the gateway's directory.
    subprocess.run(['git', 'init', '-q', str(work)], check=True)
    (work / 'SESSION_CWD_MARKER.txt').write_text('untracked in the session checkout\n')
    peer = ThreadingHTTPServer(('127.0.0.1', 0), Model)
    peer.requests = []
    peer.blocked, peer.release = threading.Event(), threading.Event()
    thread = threading.Thread(target=peer.serve_forever, daemon=True)
    thread.start()
    url = f'http://127.0.0.1:{peer.server_port}/v1'
    config = json.dumps({'gateway': {'multiplex_profiles': False},
                         'model': {'provider': 'custom', 'default': 'reads-model', 'base_url': url},
                         'auxiliary': {'title_generation': {'enabled': False}}})
    (home / 'config.yaml').write_text(config)
    # sitecustomize installs observable guards in the real -m gateway.run child, not a fake RPC runner.
    guards = tmp_path / 'guards'
    guards.mkdir()
    receipt = tmp_path / 'messaging-access.jsonl'
    (guards / 'sitecustomize.py').write_text(
        'from tests.gateway.test_session_read_commands import _install_messaging_read_guards\n'
        f'_install_messaging_read_guards({str(receipt)!r})\n')
    env = child_env()
    env.update(HOME=str(user), USERPROFILE=str(user), HERMES_HOME=str(home),
               PYTHONPATH=os.pathsep.join((str(guards), str(root))),
               OPENAI_API_KEY='loopback-only', OPENAI_BASE_URL=url, PYTHONUNBUFFERED='1')
    out = {}
    messaging_commands = [(name, arg) for name, verbs in (('agent', ('status', 'list')),
                                                        ('room', ('list', 'show room-1')))
                          for verb in verbs
                          for arg in (verb, '"' + verb.split()[0] + '"' + verb[len(verb.split()[0]):],
                                      verb + ' "unfinished')]
    messaging_commands.extend((name, arg) for name in ('agent', 'room') for arg in ('""', '"'))

    async def probe(desc):
        async with websocket(home, desc) as ws:
            created = await rpc(ws, 'session.create', request_id='reads', source='cli', toolsets=['todo'], cwd=str(work))
            sid = created['result']['session_id']
            await rpc(ws, 'prompt.submit', session_id=sid, input_id='warm', text='WARM_READS')
            deadline = time.monotonic() + 45
            while True:
                snap = (await rpc(ws, 'session.resume', session_id=sid))['result']
                if not snap['running'] and not snap['pending'] and 'RECOVERY_ACK_WARM_READS' in json.dumps(
                        snap['messages']):
                    break
                assert time.monotonic() < deadline, ('warm turn never settled', snap)
                await asyncio.sleep(.1)
            for command in ('usage', 'insights', 'profile', 'billing topup', 'diff', 'memory', 'kanban list',
                            'suggestions', 'bundles', 'usage reset', 'kanban create x',
                            'suggestions catalog', 'agents', 'resume', 'platforms pause telegram',
                            'toolsets', 'platforms', 'skills pending', 'skills reject nope', 'skills install x',
                            'memory reject nope'):
                try:
                    reply = await rpc(ws, 'slash.exec', session_id=sid, command=command)
                except TimeoutError:
                    # Name the command: an unnamed 20 s rpc timeout under load carried no evidence.
                    raise AssertionError(f'slash.exec {command!r} did not answer within the rpc bound') from None
                out[command] = reply.get('result', {}).get('output') or reply.get('error', {}).get('message')
            dispatched = await rpc(ws, 'command.dispatch', session_id=sid, name='profile', arg='')
            out['dispatch profile'] = dispatched['result']['output']
            for name, arg in [(name, '') for name in ('agent', 'room')] + messaging_commands:
                command = name + (' ' + arg if arg else '')
                for method in ('slash.exec', 'command.dispatch'):
                    params = {'command': command} if method == 'slash.exec' else {'name': name, 'arg': arg}
                    reply = await rpc(ws, method, session_id=sid, **params)
                    out[method, command] = reply.get('result', {}).get('output') or reply.get('error', {}).get('message')
    try:
        with daemon(root, home, env, barrier=False) as (proc, desc):
            asyncio.run(probe(desc))
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=20)
    finally:
        peer.shutdown()
        peer.server_close()
        thread.join(timeout=5)
    # Session/account reports: this session's live agent and this profile's store.
    assert 'reads-model' in out['usage'] and 'API calls: 1' in out['usage'], out['usage']
    assert '**Sessions:** 1' in out['insights'] and '**Messages:** 2' in out['insights'], out['insights']
    assert str(home) in out['profile'] and out['dispatch profile'] == out['profile'], out['profile']
    assert 'Nous' in out['billing topup'], out['billing topup']
    # Workspace report: the session's frozen cwd.
    assert 'SESSION_CWD_MARKER.txt' in out['diff'], out['diff']
    # Review queues and boards, read-only views.
    assert 'No pending memory writes' in out['memory'], out['memory']
    assert out['kanban list'] == '(no matching tasks)', out['kanban list']
    assert 'No suggested automations' in out['suggestions'], out['suggestions']
    assert str(home / 'skill-bundles') in out['bundles'], out['bundles']
    # Reports with no messaging handler: the classic CLI's text for this session's toolsets.
    assert '(*) todo ' in out['toolsets'] and '    web ' in out['toolsets'], out['toolsets']
    assert 'Telegram' in out['platforms'] and 'TELEGRAM_BOT_TOKEN' in out['platforms'], out['platforms']
    # The skill write-approval queue: the messaging handler's review verbs; the hub stays refused.
    assert 'No pending' in out['skills pending'] or 'pending' in out['skills pending'].lower(), out['skills pending']
    assert out['skills reject nope'] != 'unsupported_command', out['skills reject nope']
    assert out['skills install x'] == 'unsupported_command', out['skills install x']
    assert out['memory reject nope'] != 'unsupported_command', out['memory reject nope']
    # Write forms, messaging-model state and gateway-wide views stay refused (the per-session settings
    # run: tests/gateway/test_session_setting_commands.py).
    # The /memory write forms are controls (tests/gateway/test_session_memory_review.py).
    for command in ('usage reset', 'kanban create x', 'suggestions catalog',
                    'agents', 'resume', 'platforms pause telegram'):
        assert out[command] == 'unsupported_command', (command, out[command])
    for method in ('slash.exec', 'command.dispatch'):
        assert out[method, 'agent'].startswith('Usage: /agent '), out[method, 'agent']
        assert '/room' in out[method, 'room'] and 'list' in out[method, 'room'] and 'show' in out[method, 'room']
        for name, arg in messaging_commands:
            command = name + ' ' + arg
            assert out[method, command] == 'unsupported_command', (method, command, out[method, command])
    accesses = [json.loads(line) for line in receipt.read_text().splitlines()]
    processes = {row['process'] for row in accesses}
    for process in processes:
        process_rows = [row for row in accesses if row['process'] == process]
        assert sum(row['kind'] == 'installed' for row in process_rows) == 1, process_rows
    handler_processes = {row['process'] for row in accesses if row['kind'] == 'handler'}
    assert len(handler_processes) == 1, accesses
    handler_process = handler_processes.pop()
    handler_accesses = [{'kind': row['kind'], 'value': row['value']} for row in accesses
                        if row['process'] == handler_process]
    assert handler_accesses == [{'kind': 'installed', 'value': 'canonical gateway.run guards'},
                                *({'kind': 'handler', 'value': text}
                                  for text in ('/agent', '/agent', '/room', '/room'))], handler_accesses
    assert (home / 'config.yaml').read_text() == config
    assert not os.path.exists(home / 'cron' / 'jobs.json') or 'catalog' not in (home / 'cron' / 'jobs.json').read_text()
