"""Tests for the Capability & Bottleneck Surfacing Engine and Topology Graph."""

from pathlib import Path

from netorch.config import load_site_bundle
from netorch.engine import BottleneckEngine


def test_example_campus_bottlenecks_and_root_cause_graph() -> None:
    bundle = load_site_bundle(Path("./examples/campus-site"))
    engine = BottleneckEngine(bundle)

    # Downstream impact of sw-building-b includes stage switch & encoder
    downstream_b = engine.graph.downstream_of("sw-building-b")
    assert "sw-stage-unmanaged" in downstream_b
    assert "encoder-primary" in downstream_b

    # Root-cause attribution when both sw-building-a and encoder-primary are down
    root = engine.graph.find_root_cause_down(
        "encoder-primary", {"sw-building-a", "sw-building-b", "encoder-primary"}
    )
    assert root == "sw-building-a"

    findings = {f.goal_id: f for f in engine.evaluate()}
    assert findings["goal-power-resilience"].status == "blocked"
    assert "Powerline" in findings["goal-power-resilience"].plain_english_reason

    assert findings["goal-backbone"].status == "blocked"
    assert "encoder-primary" in findings["goal-backbone"].affected_downstream

    assert findings["goal-vlan"].status == "blocked"
    assert "wan-consumer-gateway" in findings["goal-vlan"].limiting_devices
    assert "sw-stage-unmanaged" in findings["goal-vlan"].limiting_devices
    assert findings["goal-vlan"].what_if_upgrade is not None

    assert findings["goal-qos"].status == "blocked"
    assert findings["goal-dhcp"].status == "blocked"
    assert findings["goal-failover"].status == "blocked"
