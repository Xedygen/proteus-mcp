"""Offline edits (tap, delete_wire, move with wires) keep the file consistent: it parses, every wire end sits
on the pin or junction that refers to it, and points[0] belongs to the first holder in the file."""
import shutil
from pathlib import Path

import pytest

from proteus_mcp import dsn, route, schematic
from proteus_mcp.devices import pins

REPO = Path(__file__).resolve().parents[1]
TEMPLATE = REPO / "labs" / "2025" / "lab5" / "taslak.pdsprj"
pytestmark = pytest.mark.skipif(not TEMPLATE.exists(), reason="labs/ not present")


@pytest.fixture
def proj(tmp_path):
    p = tmp_path / "t.pdsprj"
    shutil.copy(TEMPLATE, p)
    return p


def consistent(project):
    sheet = schematic.load(project)
    wires = {w["start"]: w for w in sheet.wires()}
    holders = schematic._holders(sheet)
    for key, hs in holders.items():
        w = wires[key]
        for i, (o, slot) in enumerate(hs):
            end = w["points"][0] if i == 0 else w["points"][-1]
            if o["type"] == "component":
                xy = pins(sheet, o)[slot]["xy"]
                assert xy == end, f"{sheet.name_of(o)} slot {slot}: pin {xy} vs wire end {end}"
            elif o["type"] == "junction":
                assert o["origin"] == end, f"junction {o['origin']} vs wire end {end}"
        assert len(hs) <= 2
    for w in sheet.wires():
        for a, b in zip(w["points"], w["points"][1:]):
            assert a[0] == b[0] or a[1] == b[1], f"diagonal segment {a} {b}"
    return sheet


def wired_and_free(project):
    sheet = schematic.load(project)
    wired, free = [], []
    for c in sheet.components():
        try:
            ps = pins(sheet, c)
        except dsn.DsnError:
            continue
        for p in ps:
            if p["hidden"] or p["bus"]:
                continue
            (wired if p["connected"] else free).append(f"{sheet.name_of(c)}.{p['name']}")
    return wired, free


def test_template_is_consistent(proj):
    consistent(proj)


def test_tap_then_delete(proj):
    wired, free = wired_and_free(proj)
    done = None
    for f in free:
        for w in wired:
            if w.split(".")[0] == f.split(".")[0]:
                continue
            try:
                done = schematic.tap(proj, f, w)
                break
            except dsn.DsnError:
                continue
        if done:
            break
    assert done, "no tap possible on the template"
    sheet = consistent(proj)
    n_tapped = len(sheet.wires())
    j = [o for o in sheet.objects if o["type"] == "junction" and o["origin"] == [round(v * schematic.GRID) for v in done["junction_grid"]]]
    n_on_j = sum(1 for k in j[0]["pointers"] if k) if j else 0
    assert n_on_j >= 3
    r = schematic.delete_wire(proj, pin=done["pin"])
    sheet = consistent(proj)
    assert len(sheet.wires()) == n_tapped - 1         # only the tap wire goes; a split wire stays split, as in Proteus
    j = [o for o in sheet.objects if o["type"] == "junction" and o["origin"] == j[0]["origin"]]
    assert j and sum(1 for k in j[0]["pointers"] if k) == n_on_j - 1


def test_connect_falls_back_to_tap(proj):
    wired, free = wired_and_free(proj)
    for f in free:
        try:
            r = schematic.connect(proj, f, wired[0])
        except dsn.DsnError:
            continue
        assert "junction_grid" in r
        consistent(proj)
        return
    pytest.skip("no free pin could reach the net")


def test_move_wired_part(proj):
    sheet = schematic.load(proj)
    comp = min((c for c in sheet.components() if any(c["pointers"])), key=lambda c: len(c["pointers"]))
    ref = sheet.name_of(comp)
    gx, gy = comp["origin"][0] / schematic.GRID, comp["origin"][1] / schematic.GRID
    for dx, dy in ((0, 3), (0, -3), (3, 0), (-3, 0), (2, 2)):
        try:
            r = schematic.move_part(proj, ref, gx + dx, gy + dy)
            break
        except dsn.DsnError:
            continue
    else:
        pytest.skip("no free spot near the resistor")
    assert r["wires_stretched"]
    consistent(proj)


def test_move_keeps_wire_direction(proj):
    """Moving a part whose pin is the wire's last point must not reverse the wire (points[0] stays with the
    first holder) and the wire must reach the pin from outside the part."""
    schematic.connect(proj, "RES#0010.1", "U3.PB0")
    consistent(proj)
    schematic.move_part(proj, "RES#0010", 48, 9)
    sheet = consistent(proj)
    comp = sheet.component("RES#0010")
    p = pins(sheet, comp)[0]
    w = next(w for w in sheet.wires() if w["start"] == comp["pointers"][0])
    a, b = (w["points"][-2], w["points"][-1]) if w["points"][-1] == p["xy"] else (w["points"][1], w["points"][0])
    sgn = lambda v: (v > 0) - (v < 0)
    assert (sgn(b[0] - a[0]), sgn(b[1] - a[1])) == (-p["out"][0], -p["out"][1])
    sheet.objects.remove(w)
    assert route.path_clear(route.Obstacles(sheet, {tuple(w["points"][0]), tuple(w["points"][-1])}), w["points"])


def test_delete_part_tidies_junctions(proj):
    """Deleting a part whose wire ends on a junction keeps the junction when two wires remain (Proteus does the
    same), with its used slots first."""
    schematic.connect(proj, "U2.Q2", "U3.PA0")
    r = schematic.tap(proj, "RES#0010.1", "U3.PA0")
    n_j = sum(1 for o in schematic.load(proj).objects if o["type"] == "junction")
    schematic.delete_part(proj, "RES#0010")
    sheet = consistent(proj)
    assert sum(1 for o in sheet.objects if o["type"] == "junction") == n_j
    for o in sheet.objects:
        if o["type"] == "junction":
            ks = o["pointers"]
            assert ks == [k for k in ks if k] + [0] * ks.count(0)


def test_wire_label(proj):
    schematic.connect(proj, "U2.Q2", "U3.PA0")
    r = schematic.add_wire_label(proj, "U3.PA0", "SIG7")
    sheet = consistent(proj)
    w = next(w for w in sheet.wires() if w["labels"] and w["labels"][0]["text"] == "SIG7")
    lab = w["labels"][0]
    assert lab["style"] == schematic._WIRE_LABEL_STYLE
    x, y = round(r["at_grid"][0] * schematic.GRID), round(r["at_grid"][1] * schematic.GRID)
    assert any(schematic._on_segment((x, y), a, b) for a, b in zip(w["points"], w["points"][1:]))
    with pytest.raises(dsn.DsnError):
        schematic.add_wire_label(proj, "U3.PA0", "OTHER")      # one label per wire
    with pytest.raises(dsn.DsnError):
        schematic.add_wire_label(proj, "U2.Q2", "AD[0..7]")   # bus name on a plain wire


def test_generators_report_their_pins(proj):
    r = schematic.add_generator(proj, "U3.PA0", 1000, name="CK1", distance_grid=10)
    consistent(proj)
    g = next(g for g in schematic.generators(proj) if g["name"] == "CK1")
    assert g["pins"] == ["U3.PA0"] and g["clock"] == "1000"
    gens = {o["labels"][0]["text"]: o for o in schematic.load(proj).objects if o["type"] == "instrument"}
    assert gens["CK1"]["flags"] == 0x100     # a chosen name; without the flag Proteus shows "REF(PIN)" instead
    schematic.tap(proj, "U2.Q2", "U3.PA0")              # a second pin on the generator's net
    g = next(g for g in schematic.generators(proj) if g["name"] == "CK1")
    assert sorted(g["pins"]) == ["U2.Q2", "U3.PA0"]


def test_supply_names_become_power_terminals(proj):
    assert schematic.add_terminal(proj, "U2.Q0", "+12V")["terminal"] == "$TERPOWER"
    assert schematic.add_terminal(proj, "U2.Q5", "VEE")["terminal"] == "$TERPOWER"
    assert schematic.add_terminal(proj, "U2.Q7", "DATA1")["terminal"] == "$TERDEFAULT"
    sheet = consistent(proj)
    texts = {o["label"]["text"] for o in sheet.objects if o["type"] == "terminal" and o["device"] == "$TERPOWER"}
    assert {"+12V", "VEE"} <= texts


def test_unwired_placeholder_terminal_is_reused(proj):
    """A template's unwired terminal straight out from the pin (2627 lab5: 8251CS beside the 74154) gets the
    wire; no second terminal of that name is stacked on it."""
    first = schematic.add_terminal(proj, "U2.Q7", "SPARE", distance_grid=4)
    sheet = schematic.load(proj)                     # make it a placeholder: drop the wire, keep the terminal
    term = next(o for o in sheet.objects if o["type"] == "terminal" and o["label"]["text"] == "SPARE")
    key = term["pointers"][0]
    sheet.objects = [o for o in sheet.objects if not (o["type"] == "wire" and o["start"] == key)]
    term["pointers"][0] = 0
    comp = sheet.component("U2")
    comp["pointers"] = [0 if k == key else k for k in comp["pointers"]]
    sheet.reschedule()
    schematic.save(proj, sheet)

    r = schematic.add_terminal(proj, "U2.Q7", "SPARE")
    assert r.get("reused") and r["terminal_grid"] == first["terminal_grid"]
    sheet = consistent(proj)
    assert sum(o["type"] == "terminal" and o["label"]["text"] == "SPARE" for o in sheet.objects) == 1
    # a different name still gets its own terminal
    assert not schematic.add_terminal(proj, "U2.Q6", "OTHER").get("reused")


def test_crowded_terminals_step_out(proj):
    """The lab5 display pins are half a grid apart: their terminals form a staircase whose labels and wires
    stay apart (checked in Proteus 2026-11-16)."""
    d = "7SEG-MPX1-CA#0005"
    ys = []
    for s in "ABCDEFGH":
        r = schematic.add_terminal(proj, f"{d}.{s}", f"SEG{s}")
        assert "note" not in r
        ys.append(r["terminal_grid"][1])
    assert ys == sorted(ys, reverse=True) and len(set(ys)) == 8
    sheet = consistent(proj)
    boxes = [b for o in sheet.objects if o["type"] == "terminal" and o["label"]["text"].startswith("SEG")
             for b in schematic._terminal_boxes(o["device"], "down", o["origin"], o["label"]["text"],
                                                (o["label"]["xy"], o["label"]["transform"]))]
    assert not any(schematic._boxes_meet(a, b) for i, a in enumerate(boxes) for b in boxes[i + 1:])


def test_label_moves_right_when_left_is_taken(proj):
    """H first, then G half a grid to its left: G's label goes right of its circle, away from the free pins
    A..F, rather than over H's label."""
    d = "7SEG-MPX1-CA#0005"
    h = schematic.add_terminal(proj, f"{d}.H", "SEGH")
    g = schematic.add_terminal(proj, f"{d}.G", "SEGG")
    assert "note" not in g and g["terminal_grid"][1] < h["terminal_grid"][1]
    sheet = consistent(proj)
    lab = next(o["label"] for o in sheet.objects if o["type"] == "terminal" and o["label"]["text"] == "SEGG")
    assert lab["transform"].hex() == schematic._LABEL_RIGHT_OF


def test_add_part_mirror_and_turned_labels(proj):
    """A mirrored copy has its pins flipped; a copy turned 90 degrees against its source gets its labels moved
    beside it (checked in Proteus 2026-11-16: net MX = U4.D0 + R1.1, labels clear of the bodies)."""
    r = schematic.add_part(proj, "U2", -25, -22, mirror="x", ref="U20")
    sheet = consistent(proj)
    src, new = sheet.component("U2"), sheet.component("U20")
    sp = {p["name"]: p for p in pins(sheet, src)}
    np_ = {p["name"]: p for p in pins(sheet, new)}
    assert (np_["D0"]["xy"][0] - new["origin"][0]) == -(sp["D0"]["xy"][0] - src["origin"][0])
    assert np_["D0"]["out"][0] == -sp["D0"]["out"][0]
    schematic.add_part(proj, "RES#0010", 0, -20, rotation=0, ref="R20")
    sheet = consistent(proj)
    res = sheet.component("R20")
    ref, val = res["labels"][0]["xy"], res["labels"][1]["xy"]
    assert ref[1] > res["origin"][1] > val[1]                 # horizontal resistor: ref above, value below
    with pytest.raises(dsn.DsnError):
        schematic.add_part(proj, "RES#0010", 5, -25, mirror="z")


def test_prune_after_proteus_delete(tmp_path):
    """Mimic Proteus deleting the lab6 8251 (the part and its wires only), then tidy the far ends."""
    p = tmp_path / "l6.pdsprj"
    shutil.copy(TEMPLATE.parents[1] / "lab6" / "taslak.pdsprj", p)
    ends = schematic.far_ends(p, "U7")
    sheet = schematic.load(p)
    u7 = sheet.component("U7")
    keys = {k for k in u7["pointers"] if k}
    for o in sheet.objects:
        if o is not u7 and "pointers" in o and o["type"] != "wire":
            o["pointers"] = [0 if k in keys else k for k in o["pointers"]]
    sheet.objects = [o for o in sheet.objects if o is not u7 and not (o["type"] == "wire" and o["start"] in keys)]
    sheet.reschedule()
    schematic.save(p, sheet)
    r = schematic.prune_orphans(p, ends)
    sheet = consistent(p)
    assert not any(o["type"] == "instrument" and o["labels"][0]["text"] == "CLOCK" for o in sheet.objects)
    left = {(o["type"], tuple(o["origin"])) for o in sheet.objects if "origin" in o}
    assert not left & set(ends)   # the far-end terminals and junctions are all gone
    assert "8251CS" in r["terminals_removed"]


def test_delete_wire_by_point(proj):
    sheet = schematic.load(proj)
    holders = schematic._holders(sheet)
    w = next(w for w in sheet.wires() if len(w["points"]) >= 2 and all(o["type"] == "component" for o, _ in holders[w["start"]]))
    a, b = w["points"][0], w["points"][1]
    mid = [(a[0] + b[0]) / 2 / schematic.GRID, (a[1] + b[1]) / 2 / schematic.GRID]
    schematic.delete_wire(proj, at_grid=mid)
    sheet = consistent(proj)
    assert all(x["start"] != w["start"] for x in sheet.wires()) or len(sheet.wires()) < len(holders)


LAB5_2026 = REPO / "labs" / "2026" / "lab5" / "taslak.pdsprj"


@pytest.fixture
def lab5_2026(tmp_path):
    if not LAB5_2026.exists():
        pytest.skip("labs/2026/lab5 not present")
    p = tmp_path / "l5.pdsprj"
    shutil.copy(LAB5_2026, p)
    return p


def test_bus_entries_are_separate_nets(lab5_2026):
    """The latch outputs A0..A15 meet the ADR bus on junctions; each entry is its own net (Proteus names it by
    its label), so the net of A0 is the A0 wire alone and the bus is bus wires only."""
    sheet = schematic.load(lab5_2026)
    a0 = schematic._target_wires(sheet, "A0")
    assert len(a0) == 1 and a0[0]["flags"] == 0 and a0[0]["labels"][0]["text"] == "A0"
    bus = schematic._target_wires(sheet, "ADR[0..19]")
    assert bus and all(w["flags"] == 1 for w in bus)


def test_bus_tap_needs_a_member_label(lab5_2026):
    with pytest.raises(dsn.DsnError, match="label"):
        schematic.tap(lab5_2026, "U6.A", "ADR[0..19]")
    with pytest.raises(dsn.DsnError, match="member"):
        schematic.tap(lab5_2026, "U6.A", "ADR[0..19]", label="A[0..3]")


def test_bus_tap_draws_a_labelled_entry(lab5_2026):
    """A free point inside a bus segment (y=16) is split with a junction; the new wire is a plain wire with the
    member label, not a bus wire and not tied to a neighbouring entry."""
    r = schematic.tap(lab5_2026, "U6.D", "ADR[0..19]", at_grid=[0, 16], label="A3")
    assert r["junction_grid"] == [0.0, 16.0] and r["label"]
    sheet = consistent(lab5_2026)
    comp, pin = schematic.find_pin(sheet, "U6", "D")
    w = next(w for w in sheet.wires() if w["start"] == comp["pointers"][pin["slot"]])
    assert w["flags"] == 0 and [l["text"] for l in w["labels"]] == ["A3"]
    assert w["style"] == schematic._wire_style(sheet, 0)
    assert len(schematic._target_wires(sheet, "A3")) == 2          # the latch's A3 entry and this one


def test_delete_part_removes_ground_behind_a_junction(lab5_2026):
    """A gate whose two inputs share one GND symbol through a junction (2627 lab5: spare 74LS27 inputs):
    deleting the gate leaves no junction with a single wire and no GND symbol on a dead stub."""
    schematic.add_part(lab5_2026, "U5", 8, -10, ref="U20")
    schematic.add_terminal(lab5_2026, "U20.Q", "GND")
    schematic.tap(lab5_2026, "U20.D", "U20.Q")
    before = schematic.load(lab5_2026)
    n_gnd = sum(o["type"] == "terminal" and o["device"] == "$TERGROUND" for o in before.objects)

    r = schematic.delete_part(lab5_2026, "U20")
    assert r["terminals_removed"] == [""]                 # the ground symbol (no label text)
    sheet = consistent(lab5_2026)
    assert sum(o["type"] == "terminal" and o["device"] == "$TERGROUND" for o in sheet.objects) == n_gnd - 1
    holders = schematic._holders(sheet)
    for j in (o for o in sheet.objects if o["type"] == "junction"):
        assert sum(1 for k in j["pointers"] if k) >= 2, f"junction at {j['origin']} left with one wire"


def test_bus_tap_is_undone_when_the_label_fails(lab5_2026, monkeypatch):
    """The entry wire and its label are one edit: if labelling fails, the file is as it was before the tap."""
    before = lab5_2026.read_bytes()

    def boom(*a, **k):
        raise dsn.DsnError("label failed")

    monkeypatch.setattr(schematic, "add_wire_label", boom)
    with pytest.raises(dsn.DsnError, match="label failed"):
        schematic.tap(lab5_2026, "U6.D", "ADR[0..19]", at_grid=[0, 16], label="A3")
    assert lab5_2026.read_bytes() == before


def test_delete_wire_keeps_template_bus_junctions(lab5_2026):
    """The 2627 lab5 ADR bus has bare two-wire junctions (A12..A14 rows at x=0).  An entry tapped onto one and
    deleted again must leave the junction and the bus segments exactly as the template has them."""
    def bus_state(sheet):
        js = {tuple(o["origin"]) for o in sheet.objects if o["type"] == "junction"}
        ws = sorted(tuple(map(tuple, w["points"])) for w in sheet.wires())
        return js, ws

    before = bus_state(schematic.load(lab5_2026))
    assert (0, 14 * schematic.GRID) in before[0]
    schematic.tap(lab5_2026, "U6.D", "ADR[0..19]", at_grid=[0, 14], label="A12")
    schematic.delete_wire(lab5_2026, pin="U6.D")
    assert bus_state(consistent(lab5_2026)) == before


def test_route_may_not_end_inside_a_wire(lab5_2026):
    """A wire that stops on another wire's segment looks like a T joint in Proteus (and becomes one after an
    edit there), so the clearance check refuses it."""
    sheet = schematic.load(lab5_2026)
    g = schematic.GRID
    with pytest.raises(dsn.DsnError, match="lies on the existing wire"):
        schematic._check_clear(sheet, [[3 * g, 16 * g], [0, 16 * g]], [[3 * g, 16 * g]])


def test_terminal_lead_stays_off_the_bus(lab5_2026):
    """A gate input three steps right of the ADR bus: its terminal must not sit on the bus or reach across it
    to a spot where the label is clear (seen 2026-12-14: A12 put on the bus at x=0)."""
    schematic.add_part(lab5_2026, "U5", 6, 16, ref="U20")         # input D at (3, 16), facing the bus
    r = schematic.add_terminal(lab5_2026, "U20.D", "A12")
    sheet = consistent(lab5_2026)
    comp, pin = schematic.find_pin(sheet, "U20", "D")
    w = next(w for w in sheet.wires() if w["start"] == comp["pointers"][pin["slot"]])
    assert min(q[0] for q in w["points"]) > 0, r                    # the bus runs along x=0
