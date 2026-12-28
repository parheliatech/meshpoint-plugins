"""rtl_tcp plugin: bind modes, config fallbacks, /proc parsing, process lifecycle and routes.

No radio hardware: the end-to-end test runs a fake ``rtl_tcp`` that really listens on a port and,
like rtl_tcp 2.0, ignores SIGTERM.
"""
import asyncio
import base64
import os
import socket
import stat
import struct
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.audit.dependencies import get_audit_writer
from src.api.auth import dependencies
from src.api.auth.jwt_session import JwtSessionService
from src.audio import sdr_registry

from apps.rtltcp.backend import listener as lmod
from apps.rtltcp.backend import dongle, netinfo, relay, routes
from apps.rtltcp.backend.listener import RtlTcpListener

# /proc/net/tcp sample: a listener on 127.0.0.1:1234 (0x04D2), one client from 192.168.1.5:50000,
# and an unrelated connection on another port. Inodes 111/222/333.
PROC_TCP = textwrap.dedent("""\
      sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
       0: 0100007F:04D2 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 111 1
       1: 0100007F:04D2 0501A8C0:C350 01 00000000:00000000 00:00000000 00000000  1000        0 222 1
       2: 0100007F:1F90 0501A8C0:C351 01 00000000:00000000 00:00000000 00000000  1000        0 333 1
""")


BLOG_V4 = {"found": True, "count": 1, "name": "RTLSDRBlog Blog V4"}
GENERIC = {"found": True, "count": 1, "name": "Realtek RTL2838UHIDIR"}


def fake_usb(root, devices):
    """Write a sysfs-like /sys/bus/usb/devices tree: [(name, vid, pid, busnum, devnum, manufacturer, product)]."""
    for name, vid, pid, bus, dev, mfr, prod in devices:
        d = Path(root) / name
        d.mkdir()
        for key, value in (("idVendor", vid), ("idProduct", pid), ("busnum", bus), ("devnum", dev),
                           ("manufacturer", mfr), ("product", prod), ("serial", "00000001")):
            (d / key).write_text(str(value) + "\n")


class DongleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name

    def test_describe_names_the_first_dongle(self):
        fake_usb(self.root, [("1-1.1", "0bda", "2838", 1, 4, "RTLSDRBlog", "Blog V4"),
                             ("1-1.4", "10c4", "ea60", 1, 5, "Silicon Labs", "CP2102")])
        info = dongle.describe(root=self.root)
        self.assertEqual((info["found"], info["count"], info["name"]), (True, 1, "RTLSDRBlog Blog V4"))

    def test_counts_every_rtl_dongle(self):
        fake_usb(self.root, [("1-1", "0bda", "2838", 1, 2, "RTLSDRBlog", "Blog V3"),
                             ("1-2", "0bda", "2832", 1, 3, "Realtek", "RTL2832U")])
        info = dongle.describe(root=self.root)
        self.assertEqual(info["count"], 2)

    def test_no_dongle(self):
        info = dongle.describe(root=self.root)
        self.assertEqual((info["found"], info["count"], info["name"]), (False, 0, ""))
        self.assertEqual(dongle.describe(root=os.path.join(self.root, "missing"))["count"], 0)


class NetinfoTests(unittest.TestCase):
    def test_listening_and_clients_on_the_port(self):
        out = netinfo.parse_tcp_table(PROC_TCP, 1234)
        self.assertTrue(out["listening"])
        self.assertEqual(out["clients"], [("192.168.1.5", 50000)])

    def test_only_the_process_sockets_count(self):
        out = netinfo.parse_tcp_table(PROC_TCP, 1234, inodes={"111"})
        self.assertEqual(out, {"listening": True, "clients": []})
        self.assertEqual(netinfo.parse_tcp_table(PROC_TCP, 1234, inodes=set()),
                         {"listening": False, "clients": []})

    def test_other_ports_are_ignored(self):
        self.assertEqual(netinfo.parse_tcp_table(PROC_TCP, 9999), {"listening": False, "clients": []})

    def test_missing_interface_has_no_address(self):
        self.assertIsNone(netinfo.interface_ipv4("nosuchif0"))
        self.assertEqual(netinfo.interface_ipv4("lo"), "127.0.0.1")


class ConfigTests(unittest.TestCase):
    def test_defaults_listen_on_localhost_only(self):
        listener = RtlTcpListener()
        self.assertEqual((listener.bind, listener.port), ("localhost", 1234))
        self.assertEqual(listener.resolve_address("localhost"), "127.0.0.1")

    def test_bad_config_values_fall_back_and_never_widen_access(self):
        with self.assertLogs(lmod.logger.name, "WARNING"):
            listener = RtlTcpListener.from_config(
                {"bind": "0.0.0.0", "port": 80, "sample_rate": 500_000, "gain_db": 99, "ppm": 1.5,
                 "keep_running": "yes"})
        self.assertEqual(listener.bind, "localhost")
        self.assertEqual((listener.port, listener.sample_rate, listener.gain_db, listener.ppm),
                         (1234, 1_024_000, None, 0))
        self.assertFalse(listener.status()["keep_running"])

    def test_good_config_values_are_used(self):
        listener = RtlTcpListener.from_config({"bind": "tailscale", "port": 5555, "sample_rate": 2_400_000,
                                               "gain_db": 30, "ppm": -3, "frequency_mhz": 433.92,
                                               "keep_running": True})
        self.assertEqual((listener.bind, listener.port, listener.ppm), ("tailscale", 5555, -3))
        self.assertTrue(listener.status()["keep_running"])

    def test_rtl_tcp_listens_privately_with_the_starting_values(self):
        listener = RtlTcpListener(bind="all", port=5555, sample_rate=2_048_000, gain_db=30, ppm=-3,
                                  frequency_mhz=433.92)
        cmd = listener.command(40123)
        self.assertEqual(cmd, ["rtl_tcp", "-a", "127.0.0.1", "-p", "40123", "-f", "433920000", "-s", "2048000",
                               "-P", "-3", "-g", "30"])
        self.assertNotIn("-T", RtlTcpListener().command(40123))

    def test_antenna_power_is_not_supported(self):
        # Antenna power (bias tee) is gone: no -T, no setter, no status fields, and stale config is ignored.
        listener = RtlTcpListener()
        self.assertNotIn("-T", listener.command(40123))
        self.assertFalse(hasattr(listener, "set_bias_tee"))
        self.assertFalse(hasattr(listener, "bias_tee"))
        status = listener.status()
        self.assertFalse(any(key.startswith("bias") for key in status))
        # A leftover bias_tee / bias_tee_capable in local.yaml must not break construction.
        RtlTcpListener.from_config({"bias_tee": True, "bias_tee_capable": True})

    def test_tailscale_mode_needs_tailscale(self):
        with mock.patch.object(netinfo, "tailscale_ipv4", return_value=None):
            with self.assertRaises(RuntimeError):
                RtlTcpListener.resolve_address("tailscale")
        with mock.patch.object(netinfo, "tailscale_ipv4", return_value="100.64.0.7"):
            self.assertEqual(RtlTcpListener.resolve_address("tailscale"), "100.64.0.7")
        self.assertEqual(RtlTcpListener.resolve_address("all"), "0.0.0.0")

    def test_bind_cannot_change_while_running(self):
        listener = RtlTcpListener()
        listener.set_bind("all")
        self.assertEqual(listener.bind, "all")
        listener._proc = mock.Mock(returncode=None, pid=1)
        with self.assertRaises(ValueError):
            listener.set_bind("localhost")
        self.assertEqual(listener.bind, "all")
        with self.assertRaises(ValueError):
            RtlTcpListener().set_bind("everyone")


FAKE_RTL_TCP = textwrap.dedent("""\
    #!{python}
    # Fake rtl_tcp: listens on -a/-p, streams a ramp to each client, logs the 5-byte commands it receives
    # (hex, one per line, to $FAKE_RTL_TCP_LOG), and ignores SIGTERM like rtl_tcp 2.0.
    import os, signal, socket, sys, threading
    log = os.environ.get("FAKE_RTL_TCP_LOG")
    args = sys.argv[1:]
    addr, port = args[args.index("-a") + 1], int(args[args.index("-p") + 1])
    signal.signal(signal.SIGTERM, lambda *a: sys.stderr.write("Signal caught, exiting!\\n"))
    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((addr, port)); srv.listen(1)
    print("listening...")
    def commands(conn):
        buf = b""
        try:
            while True:
                data = conn.recv(64)
                if not data:
                    return
                buf += data
                while len(buf) >= 5:
                    if log:
                        with open(log, "a") as fh:
                            fh.write(buf[:5].hex() + "\\n")
                    buf = buf[5:]
        except OSError:
            pass
    def serve(conn):
        threading.Thread(target=commands, args=(conn,), daemon=True).start()
        try:
            conn.sendall(b"RTL0" + bytes([0, 0, 0, 6, 0, 0, 0, 29]))
            ramp = bytes(range(256)) * 16
            while True:
                conn.sendall(ramp)
        except OSError:
            pass
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=serve, args=(conn,), daemon=True).start()
""")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(sys.platform.startswith("linux"), "reads /proc")
class EndToEndTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sdr_registry._owner = None
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        exe = Path(tmp.name) / "rtl_tcp"
        exe.write_text(FAKE_RTL_TCP.format(python=sys.executable))
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        patcher = mock.patch.dict(os.environ, {"PATH": tmp.name + os.pathsep + os.environ.get("PATH", "")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.dongle = mock.patch.object(dongle, "describe", return_value=BLOG_V4)   # a Blog V4 unless a test says not
        self.dongle.start()
        self.addCleanup(self.dongle.stop)
        self.port = free_port()
        self.cmd_log = Path(tmp.name) / "commands.log"
        env = mock.patch.dict(os.environ, {"FAKE_RTL_TCP_LOG": str(self.cmd_log)})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        sdr_registry._owner = None

    def logged_commands(self):
        return self.cmd_log.read_text().split() if self.cmd_log.exists() else []

    async def wait_for(self, check, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check():
                return True
            await asyncio.sleep(0.05)
        return False

    async def test_serves_reports_clients_and_stops_despite_ignored_sigterm(self):
        listener = RtlTcpListener(port=self.port)
        await listener.start()
        try:
            self.assertTrue(listener.running)
            self.assertEqual(sdr_registry.current_owner(), "rtltcp")
            st = listener.status()
            self.assertTrue(st["listening"])
            self.assertEqual((st["address"], st["clients"]), ("127.0.0.1", []))

            reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
            self.assertEqual(await reader.readexactly(12), b"RTL0" + bytes([0, 0, 0, 6, 0, 0, 0, 29]))
            self.assertEqual(len(await reader.readexactly(65536)), 65536)        # I/Q is relayed
            self.assertTrue(await self.wait_for(lambda: listener.status()["clients"]))
            st = listener.status()
            self.assertTrue(st["clients"][0]["address"].startswith("127.0.0.1:"))
            self.assertGreater(listener._last_client_at, 0)

            # one client at a time: a second connection is closed
            r2, w2 = await asyncio.open_connection("127.0.0.1", self.port)
            self.assertEqual(await asyncio.wait_for(r2.read(12), 3), b"")
            w2.close()

            # a retune is forwarded to rtl_tcp and becomes the tuning the waterfall is labelled with
            writer.write(struct.pack(">BI", relay.CMD_SET_FREQ, 906_875_000))
            writer.write(struct.pack(">BI", relay.CMD_SET_SAMPLE_RATE, 2_048_000))
            await writer.drain()
            self.assertTrue(await self.wait_for(lambda: len(self.logged_commands()) >= 2))
            self.assertEqual(self.logged_commands()[:2],
                             ["01" + format(906_875_000, "08x"), "02" + format(2_048_000, "08x")])
            st = listener.status()
            self.assertEqual((st["tuned_hz"], st["tuned_sample_rate"]), (906_875_000, 2_048_000))
            writer.close()
        finally:
            started = time.monotonic()
            await listener.stop()
        self.assertFalse(listener.running)
        self.assertIsNone(sdr_registry.current_owner())
        self.assertLess(time.monotonic() - started, 5)

    async def test_waterfall_snapshots_carry_the_current_tuning(self):
        listener = RtlTcpListener(port=self.port, frequency_mhz=433.92)
        await listener.start()
        try:
            self.assertEqual(listener.iq(0)["rows"], [])          # asking turns sampling on
            self.assertTrue(await self.wait_for(lambda: listener.iq(0)["rows"]))
            row = listener.iq(0)["rows"][0]
            self.assertEqual((row["center_hz"], row["sample_rate"]), (433_920_000, 1_024_000))
            data = base64.b64decode(row["iq"])
            self.assertEqual(len(data), relay.SNAPSHOT_BYTES)
            self.assertEqual(data[0] % 2, 0)                       # starts on an I byte (ramp: I bytes are even)

            reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
            await reader.readexactly(12)
            writer.write(struct.pack(">BI", relay.CMD_SET_FREQ, 915_000_000))
            await writer.drain()
            last = listener.iq(0)["rows"][-1]["seq"]

            def retuned():
                rows = listener.iq(last)["rows"]
                return rows and rows[-1]["center_hz"] == 915_000_000
            self.assertTrue(await self.wait_for(retuned))
            self.assertEqual(listener.iq(0)["center_hz"], 915_000_000)
            writer.close()
        finally:
            await listener.stop()
        self.assertEqual(listener.iq(0),
                         {"running": False, "session": None, "center_hz": None, "sample_rate": None, "rows": []})

    async def test_client_bias_tee_command_is_always_blocked(self):
        # Antenna power is unsupported: -T is never launched, and a client's bias-tee command is dropped
        # (its other commands still pass).
        listener = RtlTcpListener(port=self.port)
        await listener.start()
        try:
            with open("/proc/%d/cmdline" % listener._proc.pid, "rb") as fh:
                self.assertNotIn(b"-T", fh.read().split(b"\0"))
            reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
            await reader.readexactly(12)
            writer.write(struct.pack(">BI", relay.CMD_SET_BIAS_TEE, 1))
            writer.write(struct.pack(">BI", relay.CMD_SET_FREQ, 100_000_000))
            await writer.drain()
            self.assertTrue(await self.wait_for(lambda: self.logged_commands()))
            self.assertEqual(self.logged_commands(), ["01" + format(100_000_000, "08x")])
            self.assertEqual(listener.status()["relay"]["blocked_bias_commands"], 1)
            writer.close()
        finally:
            await listener.stop()
        self.assertIsNone(sdr_registry.current_owner())

    async def test_refuses_when_another_receiver_holds_the_dongle(self):
        sdr_registry._owner = "rtl433"
        listener = RtlTcpListener(port=self.port)
        with self.assertRaises(RuntimeError):
            await listener.start()
        self.assertFalse(listener.running)
        self.assertEqual(sdr_registry.current_owner(), "rtl433")

    async def test_port_in_use_fails_and_releases_the_dongle(self):
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", self.port))
        blocker.listen(1)
        self.addCleanup(blocker.close)
        listener = RtlTcpListener(port=self.port)
        with mock.patch.object(lmod, "_DEVICE_SETTLE_SECS", 0.01), mock.patch.object(lmod, "_LISTEN_WAIT_SECS", 0.5):
            with self.assertRaises(RuntimeError):
                await listener.start()
        self.assertFalse(listener.running)
        self.assertIsNone(sdr_registry.current_owner())

    async def test_tailscale_down_does_not_claim_the_dongle(self):
        listener = RtlTcpListener(bind="tailscale", port=self.port)
        with mock.patch.object(netinfo, "tailscale_ipv4", return_value=None):
            with self.assertRaises(RuntimeError):
                await listener.start()
        self.assertIsNone(sdr_registry.current_owner())

    async def cancel_start_when(self, listener, ready, cancels=1, launched=None):
        """Start *listener*, cancel once ready() is true, and check that everything was given back.
        launched() is the rtl_tcp process, for a moment when the listener has already let go of it."""
        start = asyncio.create_task(listener.start())
        self.assertTrue(await self.wait_for(ready))
        proc = launched() if launched else listener._proc
        self.assertEqual(sdr_registry.current_owner(), "rtltcp")
        for _ in range(cancels):
            start.cancel()
            await asyncio.sleep(0.1)
        with self.assertRaises(asyncio.CancelledError):
            await start
        self.assertIsNotNone(proc.returncode, "rtl_tcp is still running")
        self.assertFalse(listener.running)
        self.assertIsNone(listener._relay)
        await asyncio.sleep(0)
        self.assertEqual(asyncio.all_tasks() - {asyncio.current_task()}, set())
        sdr_registry.claim("rtl433")                 # another receiver can have the dongle now
        self.assertEqual(sdr_registry.current_owner(), "rtl433")

    async def test_cancel_while_waiting_for_rtl_tcp_releases_everything(self):
        for cancels in (1, 2):                       # a second cancel must not cut the cleanup short
            with self.subTest(cancels=cancels):
                sdr_registry._owner = None
                listener = RtlTcpListener(port=self.port)
                with mock.patch.object(netinfo, "process_tcp", return_value={"listening": False, "clients": []}), \
                        mock.patch.object(lmod, "_TERM_GRACE_SECS", 0.3):
                    await self.cancel_start_when(listener, lambda: listener._proc is not None, cancels)

    async def test_cancel_while_the_relay_connects_releases_everything(self):
        connecting = asyncio.Event()

        async def hang(*_args, **_kw):
            connecting.set()
            await asyncio.sleep(30)
        listener = RtlTcpListener(port=self.port)
        with mock.patch.object(relay.IqRelay, "start", hang), mock.patch.object(lmod, "_TERM_GRACE_SECS", 0.3):
            await self.cancel_start_when(listener, connecting.is_set)

    async def test_cancel_during_retry_cleanup_prevents_another_attempt(self):
        """The cleanup of a failed attempt finishes, then the cancellation stops the start."""
        listener = RtlTcpListener(port=self.port)
        cleaning, attempts = asyncio.Event(), []
        launch, clean = listener._start_locked, listener._stop_locked_no_release

        async def counted_launch():
            await launch()
            attempts.append(listener._proc)

        async def signalled_clean():
            cleaning.set()
            await asyncio.sleep(0.3)             # so the cancellation arrives during this cleanup
            await clean()

        async def first_attempt_fails():
            return len(attempts) > 1             # a second attempt would succeed and start serving
        with mock.patch.object(listener, "_start_locked", counted_launch), \
                mock.patch.object(listener, "_stop_locked_no_release", signalled_clean), \
                mock.patch.object(listener, "_wait_listening", first_attempt_fails), \
                mock.patch.object(lmod, "_DEVICE_SETTLE_SECS", 0.01), \
                mock.patch.object(lmod, "_TERM_GRACE_SECS", 0.3):
            await self.cancel_start_when(listener, cleaning.is_set, launched=lambda: attempts[0])
        self.assertEqual(len(attempts), 1)

    async def automatic_stop_with_keep_running_switched_on(self, listener, trigger):
        """Run *trigger* to start an automatic stop, switch Keep running on part way through it, and check
        that the stop still finishes."""
        closing, resume = asyncio.Event(), asyncio.Event()
        close = listener._relay.close

        async def slow_close():
            closing.set()
            await resume.wait()
            await close()
        proc = listener._proc
        with mock.patch.object(listener._relay, "close", slow_close), \
                mock.patch.object(lmod, "_TERM_GRACE_SECS", 0.3):
            trigger()
            self.assertTrue(await self.wait_for(closing.is_set))
            listener.set_keep_running(True)
            self.assertTrue(listener.busy)
            with self.assertRaises(ValueError):          # exposure stays frozen during an automatic stop too
                listener.set_bind("all")
            await asyncio.sleep(0.05)
            resume.set()
            self.assertTrue(await self.wait_for(lambda: not listener.busy))
        self.assertIsNotNone(proc.returncode, "rtl_tcp is still running")
        self.assertFalse(listener.running)
        self.assertIsNone(listener._relay)
        self.assertTrue(listener.status()["keep_running"])
        self.assertTrue(await self.wait_for(
            lambda: asyncio.all_tasks() == {asyncio.current_task()}))
        sdr_registry.claim("rtl433")                     # another receiver can have the dongle now

    async def test_keep_running_during_an_idle_stop_does_not_cut_it_short(self):
        with mock.patch.object(lmod, "_IDLE_CHECK_SECS", 0.05):
            listener = RtlTcpListener(port=self.port)
            await listener.start()

            def go_idle():
                listener._last_poll_at = listener._last_client_at = time.monotonic() - lmod._IDLE_STOP_SECS - 1
            await self.automatic_stop_with_keep_running_switched_on(listener, go_idle)

    async def test_keep_running_during_a_stop_after_rtl_tcp_exits(self):
        listener = RtlTcpListener(port=self.port)
        await listener.start()
        pid = listener._proc.pid
        await self.automatic_stop_with_keep_running_switched_on(
            listener, lambda: os.killpg(os.getpgid(pid), 9))

    async def test_unexpected_exit_releases_the_dongle(self):
        listener = RtlTcpListener(port=self.port)
        await listener.start()
        os.killpg(os.getpgid(listener._proc.pid), 9)
        for _ in range(50):
            if sdr_registry.current_owner() is None:
                break
            await asyncio.sleep(0.05)
        self.assertIsNone(sdr_registry.current_owner())
        self.assertFalse(listener.running)
        self.assertIn("exited", listener.status()["last_error"])

    async def test_cancel_during_stop_still_kills_rtl_tcp_and_releases(self):
        """A stop interrupted part way must finish: no orphaned rtl_tcp, no released dongle behind one."""
        listener = RtlTcpListener(port=self.port)
        await listener.start()
        proc = listener._proc
        with mock.patch.object(lmod, "_TERM_GRACE_SECS", 0.3):
            stop = asyncio.create_task(listener.stop())
            await asyncio.sleep(0)
            for _ in range(2):                           # repeated cancels must not cut cleanup short
                stop.cancel()
                await asyncio.sleep(0.05)
            with self.assertRaises(asyncio.CancelledError):
                await stop                               # raised only once the stop is complete
        self.assertIsNotNone(proc.returncode, "rtl_tcp is still running")
        self.assertFalse(listener.running)
        self.assertIsNone(sdr_registry.current_owner())

    async def test_who_can_connect_is_frozen_during_startup(self):
        """Exposure must not change mid-start: the relay would bind one address while status reports another."""
        started = asyncio.Event()

        async def hang():
            started.set()
            await asyncio.sleep(30)
        listener = RtlTcpListener(port=self.port)
        with mock.patch.object(listener, "_start_locked_retrying", hang):
            start = asyncio.create_task(listener.start())
            self.assertTrue(await self.wait_for(started.is_set))
            self.assertFalse(listener.running)           # the process is not up yet
            self.assertTrue(listener.busy)               # but a start is in progress
            with self.assertRaises(ValueError):
                listener.set_bind("all")
            self.assertEqual(listener.bind, "localhost")
            start.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await start
        self.assertIsNone(sdr_registry.current_owner())

    async def test_a_restart_starts_a_new_waterfall_session(self):
        listener = RtlTcpListener(port=self.port)
        await listener.start()
        first = listener.iq(0)["session"]
        self.assertIsNotNone(first)
        await listener.stop()
        await listener.start()
        try:
            self.assertNotEqual(listener.iq(0)["session"], first)
        finally:
            await listener.stop()


class RelayUnitTests(unittest.TestCase):
    def test_each_relay_has_its_own_waterfall_session(self):
        a = relay.IqRelay(1, 1_024_000)
        b = relay.IqRelay(1, 1_024_000)
        self.assertNotEqual(a.session, b.session)

    def test_a_client_bias_command_is_always_dropped(self):
        r = relay.IqRelay(1, 1_024_000)
        r._up_writer = mock.Mock()
        self.assertFalse(r.handle_command(struct.pack(">BI", relay.CMD_SET_BIAS_TEE, 1)))
        r._up_writer.write.assert_not_called()
        self.assertEqual(r.stats["blocked_bias_commands"], 1)

    def test_no_sampling_without_a_viewer(self):
        r = relay.IqRelay(100_000_000, 1_024_000)
        r._sample(bytes(relay.SNAPSHOT_BYTES * 2), time.monotonic())
        self.assertEqual(len(r._snapshots), 0)

    def test_retune_discards_a_partial_snapshot_and_holds(self):
        r = relay.IqRelay(100_000_000, 1_024_000)
        r._up_writer = mock.Mock()
        r._viewer_at = time.monotonic()
        r._sample(bytes(100), time.monotonic())
        self.assertIsNotNone(r._collect)
        self.assertTrue(r.handle_command(struct.pack(">BI", relay.CMD_SET_FREQ, 144_390_000)))
        self.assertIsNone(r._collect)
        self.assertEqual(r.center_hz, 144_390_000)
        r._sample(bytes(relay.SNAPSHOT_BYTES), time.monotonic())        # inside the hold: not sampled
        self.assertEqual(len(r._snapshots), 0)
        r._up_writer.write.assert_called_once_with(struct.pack(">BI", relay.CMD_SET_FREQ, 144_390_000))


class IqAlignmentTests(unittest.IsolatedAsyncioTestCase):
    """The stream is a ramp from 0, so I bytes are even and Q bytes odd wherever it is cut."""

    class Upstream:
        """Stands in for rtl_tcp's StreamReader: returns reads of the given sizes, then end of stream."""

        def __init__(self, sizes, before_read=lambda n: None):
            self.sizes, self.before_read, self.reads, self.pos = list(sizes), before_read, 0, 0

        async def read(self, _limit):
            self.before_read(self.reads)
            if self.reads >= len(self.sizes):
                return b""
            size = self.sizes[self.reads]
            data = bytes((self.pos + k) % 256 for k in range(size))
            self.reads += 1
            self.pos += size
            return data

    class Client:
        """Stands in for the outside client's StreamWriter, with a settable backlog."""

        def __init__(self):
            self.received, self.backlog = b"", 0
            self.transport = mock.Mock(get_write_buffer_size=lambda: self.backlog)

        def is_closing(self):
            return False

        def write(self, data):
            self.received += data

    def relay(self, sizes, before_read=lambda n: None):
        r = relay.IqRelay(100_000_000, 1_024_000)
        r._up_reader = self.Upstream(sizes, before_read)
        return r

    def assert_aligned(self, data):
        self.assertTrue(data)
        self.assertEqual(len(data) % 2, 0)
        self.assertTrue(all(b % 2 == 0 for b in data[0::2]), "Q bytes in the I positions")
        self.assertTrue(all(b % 2 == 1 for b in data[1::2]), "I bytes in the Q positions")

    async def test_odd_sized_reads_reach_the_client_complete_and_in_order(self):
        client = self.Client()
        r = self.relay([1, 1, 3, 7, 2, 1, 64, 5])         # 84 bytes
        r._client_writer = client
        await r._pump()
        self.assertEqual(client.received, bytes(range(84)))
        self.assertEqual((r.stats["bytes_in"], r.stats["bytes_to_client"], r.stats["dropped_bytes"]), (84, 84, 0))

    async def test_a_slow_client_loses_whole_pairs(self):
        client = self.Client()
        slow = {2, 3, 5}

        def before_read(n):
            client.backlog = relay.MAX_CLIENT_BUFFER if n in slow else 0
        r = self.relay([33, 7, 101, 1, 55, 9, 31, 64, 3], before_read)
        r._client_writer = client
        await r._pump()
        self.assert_aligned(client.received)
        self.assertGreater(r.stats["dropped_bytes"], 0)
        self.assertEqual(r.stats["dropped_bytes"] % 2, 0)
        self.assertEqual(r.stats["bytes_to_client"] + r.stats["dropped_bytes"], r.stats["bytes_in"])

    async def test_a_client_that_connects_after_an_odd_read_starts_on_an_i_byte(self):
        for join_at in (1, 2, 3):
            with self.subTest(join_at=join_at):
                client = self.Client()

                def before_read(n):
                    if n == join_at:
                        r._client_writer = client
                r = self.relay([5, 4, 7, 6, 9, 11], before_read)
                await r._pump()
                self.assert_aligned(client.received)

    async def test_waterfall_snapshots_start_on_an_i_byte_after_an_odd_read(self):
        def before_read(n):
            if n == 1:
                r._viewer_at = time.monotonic()
        r = self.relay([1, 5001, relay.SNAPSHOT_BYTES], before_read)
        await r._pump()
        rows = r.snapshots_since(0)
        self.assertEqual(len(rows), 1)
        data = base64.b64decode(rows[0]["iq"])
        self.assertEqual(len(data), relay.SNAPSHOT_BYTES)
        self.assert_aligned(data)


class EventLoopTests(unittest.IsolatedAsyncioTestCase):
    """Slow operating-system lookups must not hold up unrelated requests."""

    def setUp(self):
        self.listener = RtlTcpListener()
        routes.init_routes(self.listener)
        self.addCleanup(routes.reset_routes)

    async def order_of_events(self, coro_fn, slow):
        """Run *coro_fn* with *slow* (object, attribute, result) blocked until other work has run."""
        order, release = [], threading.Event()
        target, name, result = slow

        def blocked(*_args, **_kw):
            order.append("lookup starts")
            release.wait(2)
            order.append("lookup ends")
            return result
        with mock.patch.object(target, name, blocked):
            task = asyncio.create_task(coro_fn())
            for _ in range(200):
                await asyncio.sleep(0.005)
                if order:
                    break
            order.append("other request served")
            release.set()
            value = await task
        self.assertEqual(order, ["lookup starts", "other request served", "lookup ends"])
        return value

    async def test_status_with_a_slow_dongle_lookup(self):
        status = await self.order_of_events(routes.status, (dongle, "describe", GENERIC))
        self.assertEqual(status["dongle"], GENERIC)

    async def test_status_with_a_slow_network_lookup(self):
        status = await self.order_of_events(routes.status, (netinfo, "tailscale_ipv4", "100.64.0.7"))
        self.assertEqual(status["tailscale_address"], "100.64.0.7")

    async def test_status_never_contacts_tailscaled(self):
        with mock.patch.object(netinfo, "tailscale_ipv4", return_value=None), \
                mock.patch("socket.socket.connect", side_effect=AssertionError("connected to something")):
            status = await routes.status()
        self.assertIsNone(status["tailscale_address"])
        self.assertNotIn("tailscale", status)


class IdleTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_connected_client_keeps_the_server_up(self):
        listener = RtlTcpListener()
        listener._proc = mock.Mock(returncode=None, pid=1)
        listener._last_poll_at = time.monotonic() - 10_000          # nobody watching the tab
        listener._relay = mock.Mock(client={"address": "100.64.0.9:4000", "since": time.time()})
        with mock.patch.object(lmod, "_IDLE_CHECK_SECS", 0.01), \
                mock.patch.object(listener, "_stop_locked", mock.AsyncMock()) as stop:
            task = asyncio.create_task(listener._idle_watchdog())
            await asyncio.sleep(0.1)
            stop.assert_not_awaited()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_no_client_and_no_viewer_stops_it(self):
        listener = RtlTcpListener()
        listener._proc = mock.Mock(returncode=None, pid=1)
        listener._last_poll_at = listener._last_client_at = time.monotonic() - 10_000
        listener._relay = mock.Mock(client=None)
        with mock.patch.object(lmod, "_IDLE_CHECK_SECS", 0.01), \
                mock.patch.object(listener, "_stop_locked", mock.AsyncMock()) as stop:
            await asyncio.wait_for(listener._idle_watchdog(), 2)
            stop.assert_awaited_once()


class BindRouteTests(unittest.TestCase):
    def test_bind_auth_persistence_validation_and_running_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            listener = RtlTcpListener()
            routes.init_routes(listener)
            app = FastAPI()
            app.include_router(routes.router)
            audit = mock.MagicMock()
            app.dependency_overrides[get_audit_writer] = lambda: audit
            jwt = JwtSessionService(secret="test-secret-" * 8, expiry_minutes=10, session_version=1)
            dependencies.init_auth(jwt)
            path = Path(tmp) / "local.yaml"
            initial = {"plugins": {"rtltcp": {"enabled": True, "port": 5555}}, "device": {"name": "kept"}}
            path.write_text(yaml.safe_dump(initial), "utf-8")
            try:
                with mock.patch("src.config._get_local_yaml_path", return_value=path), TestClient(app) as client:
                    viewer = {"Authorization": "Bearer " + jwt.issue("viewer", "viewer")}
                    admin = {"Authorization": "Bearer " + jwt.issue("admin", "admin")}
                    self.assertEqual(client.put("/api/rtltcp/bind", json={"bind": "all"}).status_code, 401)
                    self.assertEqual(client.put("/api/rtltcp/bind", headers=viewer, json={"bind": "all"}).status_code, 403)
                    self.assertEqual(client.put("/api/rtltcp/bind", headers=admin, json={"bind": "0.0.0.0"}).status_code, 422)
                    self.assertEqual(yaml.safe_load(path.read_text()), initial)

                    res = client.put("/api/rtltcp/bind", headers=admin, json={"bind": "tailscale"})
                    self.assertEqual(res.status_code, 200, res.text)
                    self.assertEqual(res.json()["bind"], "tailscale")
                    initial["plugins"]["rtltcp"]["bind"] = "tailscale"
                    self.assertEqual(yaml.safe_load(path.read_text()), initial)
                    audit.timed_action.assert_called()

                    listener._proc = mock.Mock(returncode=None, pid=1)
                    with mock.patch.object(netinfo, "process_tcp", return_value={"listening": True, "clients": []}):
                        self.assertEqual(client.put("/api/rtltcp/bind", headers=admin, json={"bind": "all"}).status_code, 409)
                    self.assertEqual(listener.bind, "tailscale")
                    self.assertEqual(yaml.safe_load(path.read_text()), initial)
                    listener._proc = None

                    # also refused mid start/stop, before the process is up (exposure must stay frozen)
                    listener._transitioning = True
                    self.assertEqual(client.put("/api/rtltcp/bind", headers=admin, json={"bind": "all"}).status_code, 409)
                    listener._transitioning = False
                    self.assertEqual(listener.bind, "tailscale")

                    # a failed save changes nothing: the status still reports the saved values
                    with mock.patch("src.config.save_section_to_yaml", side_effect=PermissionError("read-only")):
                        res = client.put("/api/rtltcp/bind", headers=admin, json={"bind": "all"})
                        self.assertEqual((res.status_code, res.json()["detail"]), (403, "read-only"))
                        res = client.put("/api/rtltcp/keep-running", headers=admin, json={"keep_running": True})
                        self.assertEqual(res.status_code, 403)
                    body = client.get("/api/rtltcp/status", headers=admin).json()
                    self.assertEqual((body["bind"], body["keep_running"]), ("tailscale", False))

                    self.assertEqual(client.post("/api/rtltcp/start", headers=viewer).status_code, 403)
                    self.assertEqual(client.post("/api/rtltcp/stop").status_code, 401)

                    # antenna power is gone: the route no longer exists
                    self.assertEqual(client.put("/api/rtltcp/bias-tee", headers=admin,
                                                json={"bias_tee": True}).status_code, 404)
                    self.assertEqual(yaml.safe_load(path.read_text()), initial)       # nothing saved
            finally:
                routes.reset_routes()
                dependencies.reset_auth()


if __name__ == "__main__":
    unittest.main()
