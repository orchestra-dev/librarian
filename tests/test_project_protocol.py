from os import get_inheritable
from socket import AF_UNIX, SOCK_SEQPACKET, send_fds, socketpair

import pytest
from std.collections import FrozenList

from librarian.shell.project_protocol import (
    BOOT,
    INVALID,
    MAX_PACKET,
    checked_peer,
    receive,
    send,
)


def test_one_session_descriptor_lives_only_for_its_attachment() -> None:
    sender, receiver = socketpair(AF_UNIX, SOCK_SEQPACKET)
    here, there = socketpair()
    with sender, receiver, here:
        checked_peer(sender)
        with there:
            send(sender, "checkout", schema=BOOT, peer=there)
        with receive(receiver, schema=BOOT) as packet:
            assert packet is not None
            name, descriptor = packet
            assert name == "checkout"
            assert not get_inheritable(descriptor)
        here.settimeout(1)
        assert not here.recv(1)
        sender.close()
        with receive(receiver, schema=BOOT) as closed:
            assert closed is None


@pytest.mark.parametrize(
    "raw",
    FrozenList((
        b"\xff",
        b"{",
        pytest.param(b"x" * (MAX_PACKET + 1), id="oversized"),
    )),
)
def test_invalid_attachments_drop_their_descriptors(raw: bytes) -> None:
    sender, receiver = socketpair(AF_UNIX, SOCK_SEQPACKET)
    here, there = socketpair()
    with sender, receiver, here:
        with there:
            _ = send_fds(sender, (raw,), (there.fileno(),))
        with (
            pytest.raises(ConnectionError, match=INVALID),
            receive(receiver, schema=BOOT),
        ):
            pytest.fail("Invalid attachment accepted")
        here.settimeout(1)
        assert not here.recv(1)


def test_one_payload_cannot_attach_two_sessions() -> None:
    sender, receiver = socketpair(AF_UNIX, SOCK_SEQPACKET)
    here, there = socketpair()
    with sender, receiver, here:
        with there:
            _ = send_fds(
                sender, (b'"session"',), (there.fileno(), there.fileno())
            )
        with (
            pytest.raises(ConnectionError, match=INVALID),
            receive(receiver, schema=BOOT),
        ):
            pytest.fail("Multiple session descriptors accepted")
        here.settimeout(1)
        assert not here.recv(1)
