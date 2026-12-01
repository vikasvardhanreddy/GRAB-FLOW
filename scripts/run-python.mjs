import { existsSync } from 'node:fs';
import { resolve } from 'node:path';
import { spawn } from 'node:child_process';

const root = resolve(import.meta.dirname, '..');
const backend = resolve(root, 'backend');
const candidates = process.platform === 'win32'
  ? [
      [resolve(root, '.venv/Scripts/python.exe'), []],
      [process.env.PYTHON || 'py', ['-3.11']],
      ['python', []],
    ]
  : [
      [process.env.PYTHON || resolve(root, '.venv/bin/python'), []],
      ['python3.11', []],
      ['python3', []],
    ];

const [python, prefix] = candidates.find(([command]) =>
  command.includes('/') || command.includes('\\') ? existsSync(command) : true,
) || candidates.at(-1);
const child = spawn(python, [...prefix, ...process.argv.slice(2)], {
  cwd: backend,
  stdio: 'inherit',
  env: process.env,
});
child.on('error', (error) => {
  console.error(`Could not start Python (${python}): ${error.message}`);
  process.exitCode = 1;
});
child.on('exit', (code, signal) => {
  process.exitCode = code ?? (signal ? 1 : 0);
});
