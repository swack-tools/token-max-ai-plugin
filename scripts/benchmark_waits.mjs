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

// Execute the generated cell with deterministic host responses.
const {execFileSync} = await import("node:child_process");
const {fileURLToPath} = await import("node:url");
const cli = fileURLToPath(new URL("../plugins/token-max/skills/token-focus/scripts/focus.py", import.meta.url));
async function replay(args, commands, tools) {
  let cell = execFileSync("python3", [cli, "observe", ...args], {encoding:"utf8"});
  if (commands) cell = cell.replace(/const jobs = .*;/, "const jobs = " + JSON.stringify(commands) + ";");
  const results = [];
  await runInNewContext("(async () => {\n" + cell + "\n})()", {
    tools, text: value => results.push(value), yield_control: async () => {}
  });
  return results;
}
const durations = [];
const lanes = await replay(["1","2","3","4"], null, {
  async write_stdin({session_id, yield_time_ms}) {
    if (session_id === 1) return {exit_code:1};
    if (session_id === 2) return {session_id, output:"progress"};
    if (session_id === 3) throw Error("recover");
    durations.push(yield_time_ms);
    return {session_id, output:""};
  }
});
assert.equal(lanes.pop(),"tm-observed-v1 -1 0");
lanes.sort((a,b) => a.lane - b.lane);
assert.equal(lanes.length,4);
assert.equal(lanes[0].result.exit_code,1);
assert.equal(lanes[1].result.output,"progress");
assert.match(lanes[2].error,/recover/);
assert.equal(lanes[3].result.session_id,4);
assert.deepEqual(durations,[55000,110000,165000]);
for (const watch of [false,true]) {
  const calls = [];
  const commands = watch ? ["watch"] : ["first","second"];
  const results = await replay([...(watch ? ["--watch"] : []),"--launch",String(commands.length)], commands,{
    async exec_command({cmd,yield_time_ms}) {
      calls.push(cmd);
      assert.equal(yield_time_ms,30000);
      return cmd === "second" ? {exit_code:0,wall_time_seconds:30} : {session_id:10,wall_time_seconds:30};
    },
    async write_stdin({yield_time_ms}) {
      assert.equal(yield_time_ms,watch ? 300000 : 55000);
      return {exit_code:watch ? 124 : 1,wall_time_seconds:watch ? 270 : 1};
    }
  });
  assert.equal(results.pop(),watch ? "tm-observed-v1 300000 1" : "tm-observed-v1 61000 0");
  assert.deepEqual(calls,commands);
  assert.equal(results.find(r=>r.lane===0).result.exit_code,watch ? 124 : 1);
}
console.log("Generated observer replay passed for concurrent jobs and PR watch.");
