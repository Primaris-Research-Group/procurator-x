# Disposable labs (X-LAB packet 06)

A lab is a disposable, isolated Linux VM that runs one case of a lab plan ([lab-plans.md](lab-plans.md)) on one revision. The
controller leases it, sends it what the case needs, takes back bounded artifacts and retires it. The controller never runs the
code under test: without a usable lab, an attempt is blocked.

Code: `integrations/web/lab_service.py`, which holds the service, the providers and the sweeper, and `integrations/web/lab_archive.py`, which makes the source archive. Standard library only. Off by default: nothing is leased until a provider is configured and has passed its smoke protocol.

## Providers

Every provider offers `provision`, `health`, `reset`, `run`, `collect` and `destroy`, plus `list`. `provision` is idempotent per key. In the DigitalOcean pool a key belongs to one request for good: the key and the request are on record before anything is ordered, the same key with another request is refused, and a key is never used again after its lab is gone.

- **FakePool:** deterministic and in memory. It simulates every failure the service must survive: no VM isolation, unknown network, no runner, a stale image, credentials in the guest, oversized limits, a lab handed out twice, a destroy that fails, a lab that lingers after destroy, and a pool that loses a lab.
- **PoolProvider:** a pool of disposable Linux VMs that the operator manages. X talks to it only through the pool's own local adapter: a Unix socket on the controller host (`PROCURATOR_LAB_POOL_SOCKET`). The adapter holds whatever credentials the pool needs; none pass through X. The client sends only the operations below and checks every reply.

### The pool adapter protocol

One connection per request. The client writes one JSON object and closes its side, then reads one JSON object back.

```
request:  {"v": 1, "op": "provision" | "health" | "reset" | "run" | "collect" | "destroy" | "list", "args": {...}}
reply:    {"v": 1, "ok": true, "result": ...}   or   {"v": 1, "ok": false, "error": "not_found" | "<text>"}

provision {key, request: {image, limits: {cpu, memory_mb, disk_mb, minutes}, network, labels}}  -> {lab_id}
health    {lab_id} -> {state: ready|starting|gone, isolation, network, runner, fresh, boot_id,
                       limits: {cpu, memory_mb, disk_mb}, env_names: [...], home_files: [...]}
reset     {lab_id} -> health
run       {lab_id, job} -> {exit, timed_out, seconds}
collect   {lab_id} -> [{kind, name, data_b64}]
destroy   {lab_id} -> null      (error "not_found" when it is already gone)
list      {} -> [{lab_id, key}]
```

The adapter must:
- make labs from the requested image only;
- mount the source archive read-only;
- enforce the network policy (`none` or `fixture-only`) and the limits;
- report health truthfully, including the guest's environment variable names and the names of files in its home directory.

One adapter ships with X from 0.3.15: `integrations/web/lab_pool_do.py`, for DigitalOcean (below). Another pool technology needs its own, written by its operator. Until an adapter's smoke has passed, its pool is unused.

A call waits as long as its operation can take on real machines (`PoolProvider.PATIENCE`): seven minutes for `provision`, the job's own time and four minutes for `run`. Until 0.3.15 every call was given up after 60 seconds.

### The DigitalOcean pool

One lab is one droplet, made from the lab image's snapshot and destroyed after its case. `sudo bash install-lab-pool.sh` sets it up on the machine that controls the lab: a user of its own (`xlab`), the adapter and the sweeper as services, the image, and the smoke test.

| Wall | How |
|---|---|
| The token reaches nothing else | The labs live in a DigitalOcean team of their own. `setup` refuses a token that can see any machine that is not a lab |
| The token stays here | In `/var/lib/procurator-xlab/token`, for the user `xlab` only. The builder and Claude Code run as another user and cannot open the pool's socket either |
| Who may ask | The socket is for its group only, and the adapter also asks the system who is calling: root, its own user, or a user of that group. Anyone else is refused and named in the log. It answers 8 requests at once; one more is told to ask again |
| No way in but one | A firewall on the lab's tag: ssh from this machine's address. Each lab gets a new host key with its order, and the adapter speaks to no other |
| No way out | The same firewall lets nothing out, and the program in the lab checks that it cannot get out before the lab is used |
| The code under test has less than the lab | A user without rights, in a systemd sandbox: loopback only, the source read-only, one writable folder of the requested size, limits on processor, memory, processes and time (`lab_guest/guest.py`). `health` reports what that code can see and use, measured from inside |
| Results are not trusted | Only the driver's named files are read, never through a link, a pipe or a folder |
| Money | At most 2 labs at once, 60 minutes a machine and $5 a day (UTC), counted as if every open machine stayed to its last minute. `lab_pool_do.py cost` lists the days |
| Nothing is left behind | The service destroys each lab after its case and sees it gone; the sweeper runs every five minutes; the adapter ends its own machines after 60 minutes, whoever forgot them |

**The image** is named by the digest of its manifest (`lab_image.py`): the public Ubuntu image it starts from, the program in the lab, and each driver's files. The catalog has that digest, a plan pins it, and each lab computes it again from the files it really has. The operating system's packages are not in the digest: the snapshot fixes them, and the pool keeps their versions beside it. After a change to one of those files, run the installer again: it builds the new image.

## What enters a guest, and what comes out

- **In:**
  - a tar of one commit (`git archive`), marked read-only;
  - the synthetic fixtures;
  - the plan's driver, by name and digest;
  - the scenario id and version, the seed and a timeout.
- **Never in:** an environment, a token or a key. The job's `env` is always empty.
  - Archives and fixtures are refused if they hold credential files (`.env` but not `.env.example`, `id_*`, `.npmrc`, `.netrc`, `.aws/`, `.ssh/`, `*.pem`…) or credential-like text (GitHub, Anthropic, OpenAI, AWS, DigitalOcean or Slack tokens, private keys).
  - Archives are also refused for paths outside the tree, links or devices.
- **Out:** artifacts of the plan's evidence kinds only (the service writes the cleanup receipt itself), with plain names, at most 64, within the plan's `artifact_mb`. Over any limit, nothing is kept and the attempt is blocked. Kept artifacts are stored by sha256 under `lab-artifacts/<allocation>/`, beside the ledger.

## One case

`run_case` leases two labs at once, one for the base and one for the candidate, so they are certainly separate. Before either is used, each must show:
- VM isolation;
- the plan's network policy;
- a working runner;
- its image's fresh state;
- at most the requested CPU, memory and disk;
- no credential-like environment variables or files.

Anything else blocks the attempt, and the lab is destroyed. Both labs are retired whatever happens. Each record says whether the case ran or was blocked and why, along with artifacts, a cleanup receipt and times. Grading is in [lab-grading.md](lab-grading.md) (packet 07).

Leasing is also refused, before any lab is made, when:
- the provider's smoke has not passed;
- the provider charges and paid labs are not allowed with a budget reservation;
- the plan's network policy is unknown;
- a lab from this provider is quarantined;
- the plan's `concurrent_labs` are all in use;
- the same attempt was already leased.

## The ledger, the sweeper and quarantine

The ledger is a SQLite file of its own. Every allocation is written as `requested` before the pool is asked, so a crash at any point leaves a record. From there an allocation moves through:
- `provisioned`;
- `ready`;
- `running`;
- `collected`;
- `destroying`;
- `destroyed`.

It can also end as `refused` (never got a lab of its own) or `quarantined`. Every move is logged, and illegal moves are refused.

`sweep()` runs on its own, outside any job: `lab_service.py LEDGER sweep`, from a timer. It:
- destroys labs past their plan's `allocation_minutes`;
- finishes allocations abandoned after a crash (`requested` for more than two minutes): it finds their lab by key;
- retries interrupted destroys and quarantined labs;
- destroys leaked labs in the pool that carry X's key prefix but have no live allocation. It never touches labs without that prefix.

A destroy counts only when the pool then reports the lab gone and no longer lists it. Otherwise the allocation is quarantined:
- an alert is raised in the ledger, on stderr and through the optional notify hook (`lab_service.py LEDGER alerts`);
- no new lab is leased from that provider.

A later sweep that confirms the lab gone resolves the alert and lifts the block.

## The smoke protocol

`lab_service.py LEDGER smoke IMAGE`, one per provider. It uses two labs, one after the other, from the same image, and checks:
- **Fresh state:** both report fresh, with different boot ids. A marker written by a run in the first is absent from the second.
- **Resource limits:** each reports at most the requested CPU, memory and disk.
- **No production credentials:** no credential-like environment variable or home file in either.
- **Observed destruction:** after destroy, each is reported gone and is no longer listed.

The record is kept in the ledger. Until it says `passed`, the service leases nothing from that provider.

| Provider | Smoke |
|---|---|
| FakePool (tests) | passed, every test run |
| Operator pool (PoolProvider) with the DigitalOcean adapter, on virtual machines under QEMU and a stand-in for DigitalOcean's API (`.github/ci/lab_vm_gate.py`) | passed, Dec 28, 2026 |
| The same at DigitalOcean | **pending**: never run |

## Operator steps

On DigitalOcean: make a team for labs only and a token in it, then `sudo bash install-lab-pool.sh` on the machine that controls the lab. It does all of the following and ends with READY. For another pool:

1. Write the pool's local adapter. Start it with its socket readable only by the PROCURATOR user.
2. Set `PROCURATOR_LAB_POOL_SOCKET` (and `PROCURATOR_LAB_POOL_NAME`; `PROCURATOR_LAB_POOL_PAID=1` if labs cost money).
3. Run the smoke against the approved image, and keep its record.
4. Add a timer for `lab_service.py /var/lib/procurator-web/labs.sqlite3 sweep`, for example every five minutes.
