"""In Auto the controller sets the zone setpoints itself, so they cannot be set
and are neither learned nor recalled.

Run with `pytest` or `python tests/test_auto_mode.py` (needs `cryptography`)."""
import asyncio
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_setpoint_memory as base  # noqa: E402  (stubs Home Assistant, freezes time.monotonic)

coord, AC, Z = base.coord, base.AC, base.Z
AUTO, COOL, HEAT = 5, 1, 2


class AutoController(base.FakeController):
    """Like the real one: in Auto it puts its own setpoints back."""

    async def status(self, target, cols):
        if self.state[AC]["Mod"] == AUTO and self.state[AC]["Pow"] == 1:
            for z in Z:
                self.state[z].update({"StTem": 25 - 16, "StFahFlg": 0})
        return await super().status(target, cols)


async def main():
    dev = AutoController()
    c = coord.GreeZoneCoordinator(None, base.Entry(), dev)
    await base.poll(c)
    await base.poll(c, 10)                       # cooling setpoints learned
    cooling = dev.setpoints()
    assert base.raws(c.setpoint_memory[str(COOL)]) == {z: t - 16 for z, t in zip(Z, cooling)}

    await c.async_set_setpoint(Z[1], {"StTem": 6, "StFahFlg": 0})
    assert dev.state[Z[1]]["StTem"] == 6
    print("1. outside Auto a setpoint is set as before")

    c._held.clear()
    await base.poll(c, 10)
    cooling = dev.setpoints()
    sent = []
    command = dev.command

    async def recording(target, values):
        sent.append((target, dict(values)))
        await command(target, values)

    dev.command = recording
    await c.async_set_mode(AUTO)
    assert sent == [(AC, {"Pow": 1, "Mod": AUTO})], sent
    print("2. changing to Auto sends the mode and no setpoints")

    c._held.clear()
    await base.poll(c, 10)
    await base.poll(c, 10)
    assert c.auto_mode and dev.setpoints() == [25, 25, 25, 25]
    assert str(AUTO) not in c.setpoint_memory
    assert base.raws(c.setpoint_memory[str(COOL)]) == {z: t - 16 for z, t in zip(Z, cooling)}
    print("3. the controller's own Auto setpoints are not learned")

    sent.clear()
    try:
        await c.async_set_setpoint(Z[1], {"StTem": 2, "StFahFlg": 0})
        raise AssertionError("a setpoint was accepted in Auto")
    except base.Err as err:
        assert "Auto" in str(err)
    assert sent == [] and dev.state[Z[1]]["StTem"] == 9
    print("4. in Auto a setpoint is refused, with the reason")

    await c.async_set_mode(COOL)
    assert dev.setpoints() == cooling, (dev.setpoints(), cooling)
    assert base.raws(c.setpoint_memory[str(COOL)]) == {z: t - 16 for z, t in zip(Z, cooling)}
    print("5. leaving Auto brings the cooling setpoints back, Auto's 25s are not kept")

    c._held.clear()
    dev.state[AC]["Pow"] = 0
    dev.state[AC]["Mod"] = AUTO
    await base.poll(c, 10)
    assert not c.auto_mode
    await c.async_set_setpoint(Z[1], {"StTem": 5, "StFahFlg": 0})
    print("6. switched off with Auto selected: setpoints can be set")


def test_auto_mode():
    asyncio.run(main())


if __name__ == "__main__":
    test_auto_mode()
    print("OK")
