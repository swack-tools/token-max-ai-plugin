// Replay deterministic completion times through the shipped Codex helper.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";
const skill = readFileSync(new URL("../plugins/token-max/skills/token-focus/SKILL.md", import.meta.url), "utf8");
const helper = skill.split("```js\n")[1].split("```")[0];
const times = [1, 15, 54, 55, 56, 110, 180, 300, 330];
let calls = 0, fixed = 0;
for (const finish of times) {
  let elapsed = 0;
  const received = [];
  const tools = {write_stdin: async ({session_id, yield_time_ms}) => {
    calls++;
    elapsed = Math.min(finish, elapsed + yield_time_ms / 1000);
    return elapsed === finish ? {exit_code: 1} : {session_id, output: ""};
  }};
  const context = {tools, text: x => received.push(x), yield_control: async () => {}};
  await runInNewContext(helper + "\nobserveJobs([1])", context);
  assert.equal(received.length, 1);
  assert.equal(received[0].result.exit_code, 1);
  assert.equal(elapsed, finish);
  fixed += Math.ceil(finish / 55);
}
console.log({jobs: times.length, fixedToolCalls: fixed, adaptiveToolCalls: calls,
  fixedEmptyTurns: fixed - times.length, helperEmptyTurns: 0, completionEventEmptyTurns: 0});
