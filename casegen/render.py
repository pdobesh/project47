"""Render the five evidence files of one case from its spec (casegen/specs/<id>.yaml).

The output imitates what the read-only evidence profiles of Briefs 3 and 4 would collect: a header
line, then each command and its output. Times are given in the spec as minutes before
`collected_at`; identifiers (pod UIDs, container IDs, commit hashes) are derived from the case ID
with SHA-256. Nothing is random, so a spec always renders to the same bytes.
"""

from __future__ import annotations

import hashlib
import math
from datetime import datetime, timedelta, timezone

from rl_common.evidence import PROFILES

KERNEL_RELEASE = "6.1.155-176.282.amzn2023.x86_64"

# Benign kernel messages seen on healthy EKS nodes. Every case gets some, so that "any kernel
# warning" is not a signal on its own.
KERNEL_NOISE = {
    "syn_flood": "TCP: request_sock_TCP: Possible SYN flooding on port 10250. Sending cookies.  Check SNMP counters.",
    "ena_tx": (
        "ena 0000:00:05.0 eth0: Found a Tx that wasn't completed on time, qid 1, index 412. "
        "1060 msecs since last interrupt, 2072 msecs since last napi execution, napi scheduled: 1"
    ),
    "xfs_2038": (
        "xfs filesystem being remounted at /var/lib/kubelet/pods/{uid}/volume-subpaths/config/app/0 "
        "supports timestamps until 2038 (0x7fffffff)"
    ),
    "addrconf": "IPv6: ADDRCONF(NETDEV_CHANGE): eni{hex11}: link becomes ready",
    "promisc": "device eni{hex11} entered promiscuous mode",
    "exec_stack": "process '/usr/bin/aws-k8s-agent' started with executable stack",
}

CONDITIONS = {
    "memory_pressure": (
        "MemoryPressure",
        ("KubeletHasSufficientMemory", "kubelet has sufficient memory available"),
        ("KubeletHasInsufficientMemory", "kubelet has insufficient memory available"),
    ),
    "disk_pressure": (
        "DiskPressure",
        ("KubeletHasNoDiskPressure", "kubelet has no disk pressure"),
        ("KubeletHasDiskPressure", "kubelet has disk pressure"),
    ),
    "pid_pressure": (
        "PIDPressure",
        ("KubeletHasSufficientPID", "kubelet has sufficient PID available"),
        ("KubeletHasInsufficientPID", "kubelet has insufficient PID available"),
    ),
}


def render_case(spec: dict) -> dict[str, str]:
    """Return {profile: file text} for the five evidence profiles."""
    return {profile: "\n".join(RENDERERS[profile](spec)) + "\n" for profile in PROFILES}


# --- helpers -----------------------------------------------------------------------------------


def _now(spec: dict) -> datetime:
    return datetime.strptime(spec["collected_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _before(spec: dict, minutes: float) -> datetime:
    return _now(spec) - timedelta(minutes=minutes)


def _digest(*parts: object) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _uid(*parts: object) -> str:
    h = _digest(*parts)
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def _age(minutes: float) -> str:
    """kubectl's human-readable duration."""
    s = int(round(minutes * 60))
    if s < 120:
        return f"{s}s"
    m = s // 60
    if m < 10:
        return f"{m}m{s % 60}s" if s % 60 else f"{m}m"
    if m < 180:
        return f"{m}m"
    h = m // 60
    if h < 8:
        return f"{h}h{m % 60}m" if m % 60 else f"{h}h"
    if h < 48:
        return f"{h}h"
    d = h // 24
    if h < 24 * 8:
        return f"{d}d{h % 24}h" if h % 24 else f"{d}d"
    return f"{d}d"


def _size(gib: float) -> str:
    """df -h / du -h style size."""
    if gib <= 0:
        return "0"
    if gib < 1:
        return f"{max(1, round(gib * 1024))}M"
    if gib < 10:
        return f"{gib:.1f}G"
    return f"{round(gib)}G"


def _table(rows: list[list[object]], gap: int = 3) -> list[str]:
    cells = [[str(c) for c in row] for row in rows]
    widths = [max(len(row[i]) for row in cells) for i in range(len(cells[0]))]
    return [(" " * gap).join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in cells]


def _rfc(t: datetime) -> str:
    return t.strftime("%a, %d %b %Y %H:%M:%S +0000")


def _header(spec: dict, profile: str) -> str:
    return f"# evidence profile={profile} host={spec['node']} collected_at={spec['collected_at']} (read-only)"


def _extra(section: dict) -> list[str]:
    return section.get("extra", "").rstrip("\n").splitlines() if section.get("extra") else []


def _pod_ip(spec: dict, index: int) -> str:
    a, b, c, _ = spec["node_ip"].split(".")
    return f"{a}.{b}.{c}.{40 + 3 * index}"


# --- node_disk ---------------------------------------------------------------------------------


def node_disk(spec: dict) -> list[str]:
    d = spec["node_disk"]
    size, used = d["data"]["size_g"], d["data"]["used_g"]
    pct = min(100, math.ceil(used * 100 / size))
    root_used = 50 * d["root_pct"] / 100
    out = [_header(spec, "node_disk"), "$ df -hT -x overlay -x squashfs"]
    out += _table(
        [
            ["Filesystem", "Type", "Size", "Used", "Avail", "Use%", "Mounted on"],
            ["/dev/nvme0n1p1", "xfs", "50G", _size(root_used), _size(50 - root_used), f"{d['root_pct']}%", "/"],
            ["devtmpfs", "devtmpfs", "4.0M", "0", "4.0M", "0%", "/dev"],
            ["tmpfs", "tmpfs", "3.9G", "0", "3.9G", "0%", "/dev/shm"],
            ["tmpfs", "tmpfs", "1.6G", "1.1M", "1.6G", "1%", "/run"],
            ["/dev/nvme1n1", "xfs", f"{size}G", _size(used), _size(size - used), f"{pct}%", "/var/lib"],
        ]
    )
    inodes = size * 524288
    iused = round(inodes * d.get("inodes_pct", 1) / 100)
    out.append("$ df -i /var/lib")
    out += _table(
        [
            ["Filesystem", "Inodes", "IUsed", "IFree", "IUse%", "Mounted on"],
            ["/dev/nvme1n1", inodes, iused, inodes - iused, f"{d.get('inodes_pct', 1)}%", "/var/lib"],
        ]
    )
    entries = [(float(g), p) for p, g in d["du"]]
    total = sum(g for g, p in entries if p.count("/") == 3) + d.get("du_rest_g", 0.4)
    out.append("$ du -xh --max-depth=2 /var/lib 2>/dev/null | sort -rh | head -n 10")
    out += [f"{_size(g)}\t{p}" for g, p in sorted([(total, "/var/lib")] + entries, key=lambda e: -e[0])[:10]]
    out.append("$ lsof -nP +L1 2>/dev/null")
    if d.get("deleted_open"):
        rows: list[list[object]] = [["COMMAND", "PID", "USER", "FD", "TYPE", "DEVICE", "SIZE/OFF", "NLINK", "NODE", "NAME"]]
        for command, pid, user, fd, size_bytes, path in d["deleted_open"]:
            device = "259,3" if path.startswith("/var/lib/") else "259,1"
            inode = int(_digest(spec["id"], path, pid)[:6], 16) % 9_000_000 + 100_000
            rows.append([command, pid, user, fd, "REG", device, size_bytes, 0, inode, f"{path} (deleted)"])
        out += _table(rows, gap=2)
    return out + _extra(d)


# --- node_kernel -------------------------------------------------------------------------------


def _oom(spec: dict, o: dict) -> list[tuple[datetime, str]]:
    t = _before(spec, o["ago"])
    p, pid, uid, adj = o["process"], o["pid"], o.get("uid", 1001), o.get("adj", 985)
    limit_kb = o["limit_mi"] * 1024
    pod_uid = _uid(spec["id"], o["pod"]).replace("-", "_")
    cid = _digest(spec["id"], o["pod"], pid)
    scope = (
        "/kubepods.slice/kubepods-burstable.slice/"
        f"kubepods-burstable-pod{pod_uid}.slice/cri-containerd-{cid}.scope"
    )
    rss = limit_kb - 13_312
    messages = [
        f"{p} invoked oom-killer: gfp_mask=0xcc0(GFP_KERNEL), order=0, oom_score_adj={adj}",
        f"CPU: {o.get('cpu', 2)} PID: {pid + 17} Comm: {p} Not tainted {KERNEL_RELEASE} #1",
        f"memory: usage {limit_kb}kB, limit {limit_kb}kB, failcnt {o.get('failcnt', 1200)}",
        f"memory+swap: usage {limit_kb}kB, limit 9007199254740988kB, failcnt 0",
        f"oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=cri-containerd-{cid}.scope,"
        f"mems_allowed=0,oom_memcg={scope},task_memcg={scope},task={p},pid={pid},uid={uid}",
        f"Memory cgroup out of memory: Killed process {pid} ({p}) total-vm:{limit_kb * 2 + 812_340}kB, "
        f"anon-rss:{rss}kB, file-rss:{o.get('file_rss_kb', 15_872)}kB, shmem-rss:0kB, UID:{uid} "
        f"pgtables:{limit_kb // 460}kB oom_score_adj:{adj}",
    ]
    return [(t, m) for m in messages]


def node_kernel(spec: dict) -> list[str]:
    k = spec.get("node_kernel", {})
    host = spec["node"].split(".")[0]
    entries: list[tuple[datetime, str]] = []
    for key, ago in k.get("noise", []):
        h = _digest(spec["id"], key, ago)
        entries.append((_before(spec, ago), KERNEL_NOISE[key].format(uid=_uid(h), hex11=h[:11])))
    for o in k.get("oom", []):
        entries += _oom(spec, o)
    for ago, message in k.get("lines", []):
        entries.append((_before(spec, ago), message))
    entries.sort(key=lambda e: e[0])
    out = [_header(spec, "node_kernel"), "$ journalctl -k --since -3h --no-pager -o short-iso"]
    if not entries:
        out.append("-- No entries --")
    out += [f"{t:%Y-%m-%dT%H:%M:%S}+0000 {host} kernel: {m}" for t, m in entries]
    return out + _extra(k)


# --- k8s_workload ------------------------------------------------------------------------------


def _events(spec: dict, events: list, node_events: bool) -> list[str]:
    rows: list[list[object]] = []
    for e in sorted(events, key=lambda e: -e[0]):
        if node_events:
            ago, kind, reason, message = e
            rows.append(["default", _age(ago), kind, reason, f"node/{spec['node']}", message])
        else:
            ago, kind, reason, obj, message = e
            rows.append([_age(ago), kind, reason, obj, message])
    if not rows:
        return ["No resources found" + ("" if node_events else f" in {spec['namespace']} namespace.")]
    header = ["LAST SEEN", "TYPE", "REASON", "OBJECT", "MESSAGE"]
    return _table([(["NAMESPACE"] if node_events else []) + header] + rows)


def _describe(spec: dict, d: dict) -> list[str]:
    ns = spec["namespace"]
    out = [
        f"$ kubectl describe pod {d['pod']} -n {ns}",
        f"Name:             {d['pod']}",
        f"Namespace:        {ns}",
        f"Node:             {spec['node']}/{spec['node_ip']}",
        f"Start Time:       {_rfc(_before(spec, d['started_m']))}",
        f"Labels:           app={d['app']}",
        f"Status:           {d.get('phase', 'Running')}",
        f"Controlled By:    ReplicaSet/{d['pod'].rsplit('-', 1)[0]}",
        "Containers:",
        f"  {d['container']}:",
        f"    Image:          {d['image']}",
    ]
    state = d["state"]
    if state["kind"] == "Running":
        out += ["    State:          Running", f"      Started:      {_rfc(_before(spec, state['since_m']))}"]
    else:
        out += ["    State:          Waiting", f"      Reason:       {state['reason']}"]
    if d.get("last_state"):
        last = d["last_state"]
        out += [
            "    Last State:     Terminated",
            f"      Reason:       {last['reason']}",
            f"      Exit Code:    {last['exit_code']}",
            f"      Started:      {_rfc(_before(spec, last['started_m']))}",
            f"      Finished:     {_rfc(_before(spec, last['finished_m']))}",
        ]
    out += [f"    Ready:          {d['ready']}", f"    Restart Count:  {d['restarts']}"]
    for label in ("limits", "requests"):
        if d.get(label):
            out.append(f"    {label.capitalize()}:")
            out += [f"      {name + ':':<9}{value}" for name, value in d[label].items()]
    if d.get("env"):
        out.append("    Environment:")
        out += [f"      {name}:  {value}" for name, value in d["env"].items()]
    if d.get("previous_log"):
        out.append(f"$ kubectl logs {d['pod']} -n {ns} -c {d['container']} --previous --tail=10")
        out += d["previous_log"].rstrip("\n").splitlines()
    return out


def k8s_workload(spec: dict) -> list[str]:
    w = spec["k8s_workload"]
    ns, node = spec["namespace"], spec["node"]
    out = [_header(spec, "k8s_workload"), f"$ kubectl get pods -n {ns} -o wide --field-selector spec.nodeName={node}"]
    rows: list[list[object]] = [["NAME", "READY", "STATUS", "RESTARTS", "AGE", "IP", "NODE"]]
    for i, (name, ready, status, restarts, age) in enumerate(w["pods"]):
        ip = "<none>" if status in ("Evicted", "ContainerStatusUnknown") else _pod_ip(spec, i)
        rows.append([name, ready, status, restarts, age, ip, node])
    out += _table(rows)
    out.append(f"$ kubectl describe node {node} | sed -n '/^Conditions:/,/^Addresses:/p'")
    flags = w.get("node_conditions", {})
    rows = [["  Type", "Status", "Reason", "Message"], ["  ----", "------", "------", "-------"]]
    for key, (name, ok, bad) in CONDITIONS.items():
        reason, message = bad if flags.get(key) else ok
        rows.append([f"  {name}", "True" if flags.get(key) else "False", reason, message])
    rows.append(["  Ready", "True", "KubeletReady", "kubelet is posting ready status"])
    out += ["Conditions:"] + _table(rows) + ["Addresses:"]
    if w.get("describe"):
        out += _describe(spec, w["describe"])
    out.append(f"$ kubectl get events -n {ns} --sort-by=.lastTimestamp | tail -n 15")
    out += _events(spec, w.get("events", []), node_events=False)
    out.append(
        "$ kubectl get events -A --sort-by=.lastTimestamp "
        f"--field-selector involvedObject.kind=Node,involvedObject.name={node}"
    )
    out += _events(spec, w.get("node_events", []), node_events=True)
    return out + _extra(w)


# --- k8s_release -------------------------------------------------------------------------------


def k8s_release(spec: dict) -> list[str]:
    r = spec["k8s_release"]
    ns = spec["namespace"]
    out = [_header(spec, "k8s_release"), f"$ kubectl get deploy -n {ns} -o wide"]
    out += _table([["NAME", "READY", "UP-TO-DATE", "AVAILABLE", "AGE", "CONTAINERS", "IMAGES"]] + r["deployments"])
    out.append(f"$ kubectl get rs -n {ns} -l app={r['focus']} -o wide")
    rows: list[list[object]] = [["NAME", "DESIRED", "CURRENT", "READY", "AGE", "CONTAINERS", "IMAGES"]]
    rows += [[n, d, c, rd, _age(m), ctr, img] for n, d, c, rd, m, ctr, img in r["replicasets"]]
    out += _table(rows)
    commits = r["git_log"]
    full = {short: short + _digest(spec["id"], short)[:33] for short, *_ in commits}
    revision = f"main@sha1:{full[commits[0][0]]}"
    out.append("$ flux get kustomizations -A")
    rows = [["NAMESPACE", "NAME", "REVISION", "SUSPENDED", "READY", "MESSAGE"]]
    rows += [["flux-system", name, revision, "False", ready, msg.format(rev=revision)] for name, ready, msg in r["kustomizations"]]
    out += _table(rows)
    out.append(f"$ git -C /srv/fleet log -n {len(commits)} --date=iso --format='%h %ad %an: %s' -- apps/{ns}/")
    out += [f"{short} {_before(spec, ago):%Y-%m-%d %H:%M:%S} +0000 {author}: {subject}" for short, ago, author, subject in commits]
    out.append(f"$ git -C /srv/fleet show --format= {commits[0][0]} -- apps/{ns}/")
    out += r["head_diff"].rstrip("\n").splitlines()
    return out + _extra(r)


# --- backup_status -----------------------------------------------------------------------------


def backup_status(spec: dict) -> list[str]:
    b = spec["backup_status"]
    ns, name, db = b["namespace"], b["cronjob"], b["db"]
    now = _now(spec)
    minute, hour = (int(x) for x in b["schedule"].split()[:2])
    last = now.replace(hour=hour, minute=minute, second=0)
    if last > now:
        last -= timedelta(days=1)
    out = [_header(spec, "backup_status"), f"$ kubectl get cronjob {name} -n {ns}"]
    out += _table(
        [
            ["NAME", "SCHEDULE", "TIMEZONE", "SUSPEND", "ACTIVE", "LAST SCHEDULE", "AGE"],
            [name, b["schedule"], "<none>", "False", 0, _age((now - last).total_seconds() / 60), b["age"]],
        ]
    )
    out.append(f"$ kubectl get jobs -n {ns} -l app.kubernetes.io/name={name} --sort-by=.metadata.creationTimestamp")
    rows: list[list[object]] = [["NAME", "STATUS", "COMPLETIONS", "DURATION", "AGE"]]
    for days_back, status, duration in sorted(b["jobs"], key=lambda j: -j[0]):
        t = last - timedelta(days=days_back)
        done = "1/1" if status == "Complete" else "0/1"
        rows.append([f"{name}-{int(t.timestamp() // 60)}", status, done, duration, _age((now - t).total_seconds() / 60)])
    out += _table(rows)
    prefix = f"s3://{b['bucket']}/{db}/"
    out.append(f"$ aws s3 ls {prefix} --recursive | sort | tail -n {b['count']}")
    listing = []
    for i in range(b["count"]):
        run = last - timedelta(days=b["newest_days_back"] + i)
        start = run + timedelta(seconds=12)
        jitter = int(_digest(spec["id"], i)[:2], 16) % 20 if i else 0  # the newest matches its job log
        uploaded = run + timedelta(seconds=b.get("upload_s", 279) + jitter)
        key = f"{db}/{start:%Y/%m/%d}/{db}-{start:%Y%m%dT%H%M%S}Z.dump"
        listing.append(f"{uploaded:%Y-%m-%d %H:%M:%S} {b['size'] - i * b.get('growth', 0):>11} {key}")
    out += sorted(listing)
    job = f"{name}-{int(last.timestamp() // 60)}"
    out.append(f"$ kubectl logs job/{job} -n {ns} --tail=25")
    log = b.get("log") or _success_log(b, last)
    for offset, text in log:
        out.append(text if offset is None else f"{last + timedelta(seconds=offset):%Y-%m-%dT%H:%M:%S}Z {text}")
    return out + _extra(b)


def _success_log(b: dict, last: datetime) -> list:
    db, key_time = b["db"], last + timedelta(seconds=12)
    key = f"s3://{b['bucket']}/{db}/{key_time:%Y/%m/%d}/{db}-{key_time:%Y%m%dT%H%M%S}Z.dump"
    log = [[12, f"pg-backup: starting pg_dump of {db} (format=custom, compress=6)"]]
    if b.get("dump_warning"):
        table = b["dump_warning"]
        log += [
            [None, "pg_dump: warning: there are circular foreign-key constraints on this table:"],
            [None, f"pg_dump: detail: {table}"],
            [None, "pg_dump: hint: You might not be able to restore the dump without using --disable-triggers or temporarily dropping the constraints."],
        ]
    upload = b.get("upload_s", 279)
    log += [
        [upload - 41, f"pg-backup: dump finished ({b['size'] / 2**30:.2f} GiB)"],
        [upload, f"pg-backup: upload complete {key}"],
        [upload, "pg-backup: done"],
    ]
    return log


RENDERERS = {
    "node_disk": node_disk,
    "node_kernel": node_kernel,
    "k8s_workload": k8s_workload,
    "k8s_release": k8s_release,
    "backup_status": backup_status,
}
