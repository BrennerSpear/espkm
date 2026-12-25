"""Interrupt QEMU enrollment at seeded times and check both sides of the NVS commit."""

import argparse
import concurrent.futures
import http.client
import random
import ssl
import tempfile
import time
from contextlib import closing
from pathlib import Path

from authenticator import Phone, enc
from e2e_qemu import OK, PASSWORD, Client, frames
from hid_reference import expected_hid
from qemu_machine import ROOT, Machine
from tools.provision import RUNTIME_OFFSET, RUNTIME_SIZE


def interrupt(vm, phone, delay) -> tuple[float, bool]:
    with vm, closing(Client(vm)) as web, concurrent.futures.ThreadPoolExecutor(1) as pool:
        challenge = web.enroll_options()["challenge"]
        body = {
            "bootstrap_token": vm.bootstrap,
            "credential": phone.create(challenge),
            "encrypted_secret": phone.seal(PASSWORD),
        }
        result = pool.submit(web.request, "/api/enroll", body)
        assert vm.committing.wait(timeout=10), "Missed the enrollment transaction"
        start = time.monotonic()
        if delay is None:
            assert result.result(timeout=10) == OK
            return time.monotonic() - start, True
        # The only process this fixture stops is its own disposable QEMU child.
        concurrent.futures.wait([result], timeout=delay)
        vm.process.kill()
        try:
            assert result.result(timeout=5) == OK
            return time.monotonic() - start, True
        except (ConnectionError, ssl.SSLError, http.client.IncompleteRead):
            return time.monotonic() - start, False


def recovery(vm, phone):
    with vm, closing(Client(vm)) as web:
        status = web.request("/api/status")
        state = status["passkey_count"], status["has_bootstrap_token"]
        assert state in ((0, True), (1, False)), "Split NVS commit"
        assert status["configured"] == bool(state[0])
        if state[0]:
            web.request("/api/enroll/options", {"bootstrap_token": vm.bootstrap}, 401)
            opts = web.options("lock")
            assert opts["allowCredentials"] == [{"id": enc(phone.id), "type": "public-key"}]
            assert web.request("/api/lock", {"credential": phone.get(opts["challenge"])}) == OK
            assert frames(vm, "keyboard") == expected_hid("lock")[0]
        else:
            assert web.enroll_options()["excludeCredentials"] == []
            assert web.options("lock")["allowCredentials"] == []
            assert not vm.frames
        return state[0]


def exercise(vm, trials):
    phone = Phone()
    vm.guard(phone, PASSWORD)
    with vm, closing(Client(vm)) as web:
        assert web.request("/api/status")["has_bootstrap_token"]
    # Restore only this VM's pre-enrollment baseline at the start of each independent trial.
    baseline = vm.flash.read_bytes()
    duration, _ = interrupt(vm, phone, None)
    print(f"Calibrated {duration * 1000:.1f} ms from pre-commit trace to response")
    rng = random.Random("ESPKM")
    # Bracket the seeded interruptions with an immediate cut and a cut as
    # soon as the reply arrives. Scheduling jitter can exceed the calibration.
    samples = [0.0, 10.0] + [duration * rng.random() ** 2 for _ in range(trials - 2)]
    committed, partial, acknowledged = 0, 0, 0
    runtime = slice(RUNTIME_OFFSET, RUNTIME_OFFSET + RUNTIME_SIZE)
    for index, delay in enumerate(samples, 1):
        vm.flash.write_bytes(baseline)
        _, replied = interrupt(vm, phone, delay)
        changed = baseline[runtime] != vm.flash.read_bytes()[runtime]
        count = recovery(vm, phone)
        assert not replied or count, "An acknowledged enrollment was lost on power cut"
        acknowledged += replied
        committed += count
        partial += changed and not count
        print(
            f"{index:02d}/{trials}: " + ("enrolled, token spent" if count else "empty, token valid")
        )
    assert 0 < committed < trials, "Timing missed one side of the commit"
    assert acknowledged, "No power cut followed a successful enrollment response"
    print(
        f"PASS {trials} power cuts, {committed} committed, {trials - committed} rolled back, "
        f"{partial} recoveries from modified precommit flash, no split state, "
        f"all {acknowledged} acknowledged enrollments retained"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, default=ROOT / "build-qemu")
    parser.add_argument("--trials", type=int, default=20)
    args = parser.parse_args()
    if args.trials < 2 or not __debug__:
        parser.error("Requires at least two trials and enabled Python assertions")
    with tempfile.TemporaryDirectory(prefix="espkm-cuts-") as td:
        exercise(Machine(Path(td), args.build.resolve()), args.trials)


if __name__ == "__main__":
    main()
