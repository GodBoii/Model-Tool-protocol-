"""Compute grouped seats plus spares using two explicit, local MTP tool calls."""

import argparse
import asyncio

from mtp import CalculatorToolkit, ExecutionPlan, ToolBatch, ToolCall, ToolRegistry


async def count_seats(groups: int, seats: int, spare: int) -> int:
    tools = ToolRegistry()
    tools.register_toolkit_loader("calculator", CalculatorToolkit())
    plan = ExecutionPlan(batches=[
        ToolBatch(mode="sequential", calls=[
            ToolCall(id="grouped", name="calculator.multiply", arguments={"a": groups, "b": seats}),
            ToolCall(id="total", name="calculator.add",
                     arguments={"a": {"$ref": "grouped"}, "b": spare}, depends_on=["grouped"]),
        ]),
    ])
    results = await tools.execute_plan(plan)
    for result in results:
        if not result.success:
            raise RuntimeError(f"{result.tool_name}: {result.error}")
    return results[-1].output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--groups", type=int, default=3)
    parser.add_argument("--seats", type=int, default=8, help="seats per group")
    parser.add_argument("--spare", type=int, default=2)
    args = parser.parse_args()
    if min(args.groups, args.seats, args.spare) < 0:
        parser.error("seat and group counts must be nonnegative")
    print(f"Total seats: {asyncio.run(count_seats(args.groups, args.seats, args.spare))}")


if __name__ == "__main__":
    main()
