import { expect, test } from "vitest";
import { checkUrl, describe } from "./api";
import { duration, stages, taskDuration } from "./format";

test("durations", () => {
  expect([duration(5), duration(65), duration(3700)]).toEqual(["5s", "1m 5s", "1h 1m"]);
  expect(taskDuration({ started_at: null, finished_at: null })).toBe("");
  expect(taskDuration({ started_at: "2026-01-01T00:00:00Z", finished_at: "2026-01-01T00:01:00Z" })).toBe("1m 0s");
});

test("stages show only what was reached", () => {
  expect(stages("running").map((s) => s.status)).toEqual(["done", "done", "now", "ahead", "ahead"]);
  expect(stages("completed").every((s) => s.status === "done")).toBe(true);
  expect(stages("failed")).toEqual([]);
});

test("the token is never sent over plain HTTP to another machine", () => {
  expect(checkUrl("https://box.example.ts.net/x")).toBe("https://box.example.ts.net");
  expect(checkUrl("http://127.0.0.1:8787")).toBe("http://127.0.0.1:8787");
  expect(() => checkUrl("http://100.64.0.1:8787")).toThrow();
});

test("validation errors read as sentences", () => {
  expect(describe([{ loc: ["body", "test_commands", 0], msg: "Value error, Use one command." }])).toBe("test commands: Use one command.");
});
