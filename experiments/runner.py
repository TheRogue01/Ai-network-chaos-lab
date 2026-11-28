"""ExperimentRunner: runs one scenario end to end and returns a JSON-friendly result."""

import json
import threading
import time
import uuid

from experiments.scenarios import SCENARIOS, build_comparison

BASIS = ("application-level simulation on loopback; UDP loss is sequence-number based "
         "and is not physical packet loss")


class ExperimentError(Exception):
    """The experiment could not be run (bad scenario, missing server, already running...)."""


def format_value(value, unit=""):
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return f"{value}" + (f" {unit}" if unit else "")
    if isinstance(value, float):
        text = f"{value:.1f}"
        return text + (unit if unit == "%" else (f" {unit}" if unit else ""))
    return str(value)


def comparison_text(result):
    """Plain-text before / during / after table (used by the command-line demo)."""
    width = max([34] + [len(row["label"]) + 2 for row in result["comparison"]])
    lines = [f"{result['scenario_name']} on {result['target_server']} "
             f"(seed {result['seed']}, took {result['duration_s']:.1f} s)",
             f"{'metric':{width}}{'baseline':>16}{'with problem':>16}{'after recovery':>16}"]
    for row in result["comparison"]:
        u = row["unit"]
        lines.append(f"{row['label']:{width}}{format_value(row['baseline'], u):>16}"
                     f"{format_value(row['problem'], u):>16}{format_value(row['recovery'], u):>16}")
    lines.append(f"Problem measurable: {'yes' if result['effect_observed'] else 'NO'} ({result['effect_text']})")
    if result["problem_left_active"]:
        lines.append("Recovery: not run, the problem was left active on purpose")
    else:
        lines.append(f"Recovery verified: {'yes' if result['recovery_verified'] else 'NO'} ({result['verify_text']})")
    return "\n".join(lines)


class ExperimentRunner:
    def __init__(self, lab, collector=None):
        self.lab = lab
        self.collector = collector
        self.history = []
        self._lock = threading.Lock()

    # ---------- lookup and validation ----------

    def scenarios(self):
        return list(SCENARIOS.values())

    @staticmethod
    def get_scenario(scenario_id):
        try:
            return SCENARIOS[scenario_id]
        except KeyError:
            raise ExperimentError(f"unknown scenario '{scenario_id}'") from None

    @staticmethod
    def resolve_params(scenario, overrides=None):
        params = {p.key: float(p.default) for p in scenario.params}
        known = {p.key: p for p in scenario.params}
        for key, value in (overrides or {}).items():
            if key not in known:
                raise ValueError(f"unknown parameter '{key}' for scenario '{scenario.id}'")
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"{known[key].label} must be a number") from None
            spec = known[key]
            if not (spec.minimum <= number <= spec.maximum):
                raise ValueError(f"{spec.label} must be between {spec.minimum:g} and {spec.maximum:g}")
            params[key] = number
        return params

    def pick_server(self, scenario):
        for node in self.lab.servers():
            if node.protocol == scenario.protocol:
                return node
        raise ExperimentError(f"this scenario needs a {scenario.protocol.upper()} server, "
                              f"and the lab has none")

    def measure_now(self, scenario_id, params=None):
        """Run only the scenario's measurements on the current conditions.

        Used later to re-test after an AI-recommended recovery.
        """
        scenario = self.get_scenario(scenario_id)
        p = self.resolve_params(scenario, params)
        node = self.pick_server(scenario)
        return scenario.measure(self.lab, node, p)

    # ---------- monitoring probes ----------

    def _pause_probes(self):
        c = self.collector
        if c is None or c.probe_interval_s is None:
            return None
        old = c.probe_interval_s
        c.probe_interval_s = None
        c.sample_once()                  # stops the probe workers
        return old

    def _resume_probes(self, old):
        if old is not None:
            self.collector.probe_interval_s = old     # workers return on the next sampling tick

    # ---------- the experiment ----------

    def run(self, scenario_id, params=None, seed=42, keep_problem=None, progress=None):
        scenario = self.get_scenario(scenario_id)
        p = self.resolve_params(scenario, params)
        node = self.pick_server(scenario)
        if not self._lock.acquire(blocking=False):
            raise ExperimentError("another experiment is already running")

        old_probe_interval = None
        try:
            t0 = time.time()
            timeline = []

            def note(message):
                timeline.append({"t_offset_s": round(time.time() - t0, 2), "message": message})
                if progress:
                    progress(message)

            old_probe_interval = self._pause_probes()
            if old_probe_interval is not None:
                note("Monitoring probes paused so they cannot disturb the measurements.")

            keep = scenario.keep_active_default if keep_problem is None else bool(keep_problem)
            problem_applied = False
            try:
                # 1. prepare
                if node.status != "online":
                    note(f"{node.name} was offline, starting it.")
                    if not node.start():
                        raise ExperimentError(f"cannot start {node.name}: {node.last_error}")
                node.engine.clear_all()
                node.engine.reset_stats()
                node.engine.reseed(seed)
                note(f"Clean starting state on the link of {node.name} (random seed {seed}).")

                # 2. baseline
                note("Phase 1: measuring the healthy baseline...")
                baseline = scenario.measure(self.lab, node, p)

                # 3. problem
                node.engine.reseed(seed)
                note(f"Phase 2: injecting the problem ({scenario.name})...")
                scenario.apply(self.lab, node, p)
                problem_applied = True
                config_applied = node.engine.get_config()
                server_stopped = node.status != "online"
                note("Measuring with the problem active...")
                problem = scenario.measure(self.lab, node, p)
                effect_ok, effect_text = scenario.effect(baseline, problem, p)
                note(f"Problem measurable: {'yes' if effect_ok else 'NO'}. {effect_text}")

                # 4. recovery
                recovery, verified, verify_text = None, None, None
                if keep:
                    note("The problem was left active on purpose, so it can be diagnosed.")
                else:
                    note("Phase 3: recovering (removing the problem)...")
                    scenario.recover(self.lab, node, p)
                    problem_applied = False
                    note("Measuring after recovery...")
                    recovery = scenario.measure(self.lab, node, p)
                    verified, verify_text = scenario.verify(baseline, recovery, p)
                    note(f"Recovery verified: {'yes' if verified else 'NO'}. {verify_text}")
            except Exception as exc:
                if problem_applied and not keep:
                    try:
                        scenario.recover(self.lab, node, p)
                    except Exception:
                        pass
                if isinstance(exc, ExperimentError):
                    raise
                raise ExperimentError(f"experiment failed: {exc}") from exc

            finished = time.time()
            events = []
            for source in (node.server.events, node.proxy.events, node.engine.events):
                try:
                    events += [e for e in list(source) if e["time"] >= t0]
                except RuntimeError:
                    pass
            events.sort(key=lambda e: e["time"])

            result = {
                "id": uuid.uuid4().hex[:8],
                "scenario_id": scenario.id,
                "scenario_name": scenario.name,
                "description": scenario.description,
                "expectation": scenario.expectation,
                "protocol": scenario.protocol,
                "target_server": node.name,
                "seed": seed,
                "params": p,
                "started_at": t0,
                "finished_at": finished,
                "duration_s": finished - t0,
                "config_applied": config_applied,
                "server_stopped": server_stopped,
                "baseline": baseline,
                "problem": problem,
                "recovery": recovery,
                "comparison": build_comparison(scenario, baseline, problem, recovery),
                "effect_observed": effect_ok,
                "effect_text": effect_text,
                "recovery_verified": verified,
                "verify_text": verify_text,
                "problem_left_active": keep,
                "link_counters": node.engine.get_stats(),
                "timeline": timeline,
                "events": events[-100:],
                "basis": BASIS,
            }
            self.history.append(result)
            return result
        finally:
            self._resume_probes(old_probe_interval)
            self._lock.release()


def to_json(result):
    return json.dumps(result, indent=2, default=str)
