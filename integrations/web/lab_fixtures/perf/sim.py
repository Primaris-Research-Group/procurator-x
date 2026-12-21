#!/usr/bin/env python3
"""X-LAB packet 15: a deterministic benchmark simulator over the synthetic fixtures in this folder. Standard library only.

A measurement depends on the fixture, the machine, the revision, the seed and the trial number, through a hash, so the same
inputs always give the same numbers. Each seed has its own workload (a factor both arms share, which pairing removes), each
machine a small factor, the box drifts slowly with the trial counter (which interleaving cancels), and every trial has noise.

    python3 sim.py measure --fixture latency.json --machine m1 --revision <sha> --seed 3 --trial 17
prints {"metrics": {...}, "outputs": {...}, "seconds": n} or nothing (a build whose benchmark prints nothing).
"""
import hashlib
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROFILE = {'cpu': 'synthetic-8c', 'memory_gb': 16, 'image': 'sha256:' + 'f' * 64}


def load(name):
    with open(os.path.join(HERE, name) if not os.path.isabs(name) else name) as f:
        return json.load(f)


def _rng(*parts):
    return random.Random(int(hashlib.sha256('|'.join(map(str, parts)).encode()).hexdigest()[:16], 16))


def measure(fx, machine, revision, seed, trial):
    v = fx['variants'].get(revision)
    if v is None or v.get('missing'):
        return None
    seed_f = 1 + _rng('seed', seed).gauss(0, fx['seed_spread'])
    machine_f = 1 + _rng('machine', machine).gauss(0, fx['machine_spread'])
    drift = 1 + fx['drift_per_trial'] * trial
    noise = 1 + _rng('noise', machine, revision, seed, trial).gauss(0, fx['noise_sd'])
    cpu_noise = 1 + _rng('cpu', machine, revision, seed, trial).gauss(0, fx['noise_sd'])
    speed = v['speed']
    if v.get('speed_below_seed') and seed < v['speed_below_seed'][0]:      # a change tuned to the seeds it was developed on
        speed = v['speed_below_seed'][1]
    t = fx['base_ms'] * seed_f * machine_f * drift * speed * noise
    cpu = fx['cpu_ms'] * seed_f * machine_f * speed * cpu_noise
    items = int(round(fx['items'] * v['items_factor']))
    metrics = {'p95_latency_ms': round(t, 3), 'cpu_ms': round(cpu, 3), 'items_per_cpu_s': round(fx['items'] / (cpu / 1000.0), 3)}
    return {'metrics': metrics, 'outputs': {'items_processed': items, 'errors': v.get('errors', 0)}, 'seconds': fx['trial_seconds']}


def profile(machine):
    return dict(PROFILE)


class FixtureRunner:
    """The runner the tests use: in process, over one fixture; it records every call so a test can check the seeds and
    the order. `hook(n)` runs before each measurement (a test cancels from there)."""

    def __init__(self, fixture, profiles=None, hook=None):
        self.fx = load(fixture) if isinstance(fixture, str) else fixture
        self.calls, self.profiles, self.hook = [], profiles or {}, hook

    def profile(self, machine):
        return self.profiles.get(machine) or profile(machine)

    def measure(self, machine, revision, seed, trial):
        self.calls.append((machine, revision, seed, trial))
        if self.hook:
            self.hook(len(self.calls))
        return measure(self.fx, machine, revision, seed, trial)


def main(argv):
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument('cmd', choices=['measure', 'profile'])
    p.add_argument('--fixture', default='latency.json')
    p.add_argument('--machine', required=True)
    p.add_argument('--revision')
    p.add_argument('--seed', type=int)
    p.add_argument('--trial', type=int)
    a = p.parse_args(argv)
    if a.cmd == 'profile':
        print(json.dumps(profile(a.machine)))
        return 0
    out = measure(load(a.fixture), a.machine, a.revision, a.seed, a.trial)
    if out is not None:
        print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
