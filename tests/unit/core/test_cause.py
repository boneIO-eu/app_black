import asyncio

from boneio.core.cause import caused, current


def test_a_cause_has_its_kind_a_number_and_the_details_given():
    assert current() is None
    with caused("input", id="in1", name=None, event_type="single"):
        cause = current()
        assert cause == {"kind": "input", "seq": cause["seq"], "id": "in1", "event_type": "single"}
        assert cause["seq"] >= 1
    assert current() is None


def test_a_nested_block_has_a_later_number_and_the_outer_one_returns():
    with caused("panel"):
        outer = current()
        with caused("timer"):
            assert current()["kind"] == "timer"
            assert current()["seq"] > outer["seq"]
            with caused(None):
                assert current() is None
        assert current() is outer


def test_a_task_started_in_the_block_keeps_the_cause_after_it():
    async def main():
        seen = []

        async def later():
            await asyncio.sleep(0)
            seen.append(current())

        with caused("schedule", id="s1"):
            task = asyncio.create_task(later())
        assert current() is None
        await task
        return seen

    (seen,) = asyncio.run(main())
    assert seen["kind"] == "schedule" and seen["id"] == "s1"
