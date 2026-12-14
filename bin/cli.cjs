#!/usr/bin/env node
'use strict';

const { spawnSync } = require('node:child_process');
const { join } = require('node:path');
const { createInterface } = require('node:readline');

const root = join(__dirname, '..');
const agents = [
  ['Claude Code', '--claude'],
  ['Codex', '--codex'],
  ['Google Antigravity', '--antigravity'],
  ['OpenCode (this folder)', '--opencode'],
];

function run(command, args) {
  const result = spawnSync(command, args, { stdio: 'inherit' });
  if (result.error) console.error(`Could not start ${command}. Check that it is installed.`);
  process.exitCode = result.status ?? 1;
}

function main(args) {
  const [flag] = args;
  if (args.length === 0 && process.stdin.isTTY) {
    console.log('System Design from Code\n');
    agents.forEach(([name], i) => console.log(`  ${i + 1}. ${name}`));
    const rl = createInterface({ input: process.stdin, output: process.stdout });
    rl.question('\nChoose an assistant by number, or press Enter to cancel: ', answer => {
      rl.close();
      if (!answer.trim()) return;
      const agent = agents.find((_, i) => String(i + 1) === answer.trim());
      if (agent) return main([agent[1]]);
      console.error('Unknown choice. Nothing was installed.');
      process.exitCode = 2;
    });
    return;
  }
  if (flag === '--demo' && args.length === 1) {
    return run('python3', ['-B', join(root, 'system-design-from-code/scripts/card_run.py'), '--demo']);
  }
  if (flag === '--opencode' && args.length === 1) args.push('.');
  if (agents.some(([, option]) => flag === option) && args.length === (flag === '--opencode' ? 2 : 1)) {
    run('sh', [join(root, 'install.sh'), ...args]);
    if (!process.exitCode) {
      console.log('Start a new chat in your project and ask:');
      console.log('Use system-design-from-code. What might slow down first if traffic grew 10 times?');
    }
    return;
  }
  console.log('Usage: npx github:nishank23/system-design-from-code [option]');
  for (const [name, option] of agents) console.log(`  ${option.padEnd(18)}${name}`);
  console.log('  --opencode PATH   Install in another project folder');
  console.log('  --demo            Try two examples without installing the skill');
  process.exitCode = (flag === '--help' || flag === '-h') && args.length === 1 ? 0 : 2;
}

main(process.argv.slice(2));
