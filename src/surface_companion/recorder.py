"""Turn samples taken while a game ran into an explanation of what was holding it back."""
from __future__ import annotations

SLOW_MHZ = 1000        # a core this slow while others work means something is forcing the processor down


def summarize(samples: list[dict]) -> list[str]:
    if len(samples) < 5:
        return ["Too short to tell anything: record at least a minute of the part that stutters."]
    out, findings = [f"{len(samples)} readings."], []

    def share(hits: int) -> int:
        return round(100 * hits / len(samples))

    gpu = [s["gpu"] for s in samples if (s.get("gpu") or {}).get("mhz") is not None]
    if gpu:
        clocks = sorted(g["mhz"] for g in gpu)
        temps = [g["temp"] for g in gpu if g.get("temp") is not None]
        out.append(f"NVIDIA clock: {clocks[0]:g} to {clocks[-1]:g} MHz, middle value {clocks[len(clocks) // 2]:g}.")
        if temps:
            out.append(f"NVIDIA temperature: up to {max(temps):g} °C.")
        for reason in sorted({r for g in gpu for r in g.get("reasons", [])} - {"Idle"}):
            percent = share(sum(reason in g.get("reasons", []) for g in gpu))
            if percent >= 10:
                findings.append(f"The NVIDIA GPU was held back by '{reason}' {percent}% of the time.")
    elif any((s.get("gpu") or {}).get("present") for s in samples):
        findings.append("The NVIDIA GPU never reported a clock: the game may not have been running on it.")
    intel = [s["igpu"] for s in samples if (s.get("igpu") or {}).get("mhz") is not None]
    if intel:
        clocks = sorted(g["mhz"] for g in intel)
        top = max((g.get("max_mhz") or 0) for g in intel)
        out.append(f"Intel graphics clock: {clocks[0]:g} to {clocks[-1]:g} MHz, middle value "
                   f"{clocks[len(clocks) // 2]:g}" + (f" (it can reach {top:g})." if top else "."))
        for reason in sorted({r for g in intel for r in g.get("reasons", [])}):
            percent = share(sum(reason in g.get("reasons", []) for g in intel))
            if percent >= 10:
                findings.append(f"The Intel graphics were held back by '{reason}' {percent}% of the time.")
        if top and clocks[len(clocks) // 2] < 0.6 * top and not findings:
            findings.append("The Intel graphics ran well below their top speed for most of the recording and nothing "
                            "was holding them back: they weren't the limit, or the game wasn't drawing on them.")
    cpu = [s["cpu"] for s in samples if (s.get("cpu") or {}).get("cores")]
    if cpu:
        slow = share(sum(max(c["cores"]) < SLOW_MHZ for c in cpu))
        out.append(f"Processor: average {round(sum(c['avg_mhz'] for c in cpu) / len(cpu))} MHz.")
        if slow >= 5:
            findings.append(f"Every processor core was below {SLOW_MHZ} MHz {slow}% of the time.")
    counts = [s["throttled"] for s in samples if s.get("throttled") is not None]
    if counts and counts[-1] > counts[0]:
        findings.append(f"The processor overheated and slowed itself {counts[-1] - counts[0]} times.")
    busy = share(sum(bool(s.get("load")) and max(s["load"]) >= 95 for s in samples))
    if busy >= 30:
        findings.append(f"One processor thread was flat out {busy}% of the time: the game is limited by single-core "
                        "speed, which more cores won't change.")
    return out + (findings or ["Nothing was throttling. Stutter then usually comes from the game or from shaders "
                               "being compiled: let Steam finish 'Processing Vulkan shaders' before playing."])
