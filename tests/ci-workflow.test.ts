import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { parse } from 'yaml';
import { describe, expect, it } from 'vitest';

/**
 * Regression test for a real defect: the first CI workflow shipped with an unquoted `:` inside a
 * step name (`Lint (ratchet: debt may only shrink)`), which is invalid YAML. GitHub accepted the
 * push, created a run, produced **zero jobs**, and reported "workflow file issue" — i.e. CI was
 * silently not running at all, which is exactly the failure mode a gate must never have.
 *
 * These assertions keep the pipeline honest: the file must parse, must trigger, and must actually
 * execute the quality gates.
 */

const WORKFLOW_DIR = join(import.meta.dirname, '..', '.github', 'workflows');

interface WorkflowStep {
  name?: string;
  uses?: string;
  run?: string;
}

interface WorkflowJob {
  steps?: WorkflowStep[];
}

interface Workflow {
  name?: string;
  on?: unknown;
  jobs?: Record<string, WorkflowJob>;
}

const workflowFiles = readdirSync(WORKFLOW_DIR).filter((file) => file.endsWith('.yml') || file.endsWith('.yaml'));

function loadWorkflow(file: string): Workflow {
  return parse(readFileSync(join(WORKFLOW_DIR, file), 'utf8')) as Workflow;
}

describe('CI workflows', () => {
  it('has at least one workflow', () => {
    expect(workflowFiles.length).toBeGreaterThan(0);
  });

  for (const file of workflowFiles) {
    describe(file, () => {
      it('is valid YAML with a name, trigger and jobs', () => {
        const workflow = loadWorkflow(file);
        expect(workflow.name, 'workflow name').toBeTruthy();
        expect(workflow.on, 'trigger block').toBeTruthy();
        expect(Object.keys(workflow.jobs ?? {}).length).toBeGreaterThan(0);
      });

      it('defines executable steps and never an empty run', () => {
        const workflow = loadWorkflow(file);
        for (const [jobId, job] of Object.entries(workflow.jobs ?? {})) {
          const steps = job.steps ?? [];
          expect(steps.length, `${jobId} has steps`).toBeGreaterThan(0);
          for (const step of steps) {
            expect(Boolean(step.uses || step.run), `${jobId}: step needs uses or run`).toBe(true);
            if (step.run !== undefined) expect(step.run.trim()).not.toBe('');
          }
        }
      });
    });
  }

  it('runs the full quality gate that `npm run verify` runs locally', () => {
    const ci = loadWorkflow('ci.yml');
    const commands = Object.values(ci.jobs ?? {})
      .flatMap((job) => job.steps ?? [])
      .map((step) => step.run ?? '')
      .join('\n');

    for (const required of [
      'npm ci',
      'npm run typecheck',
      'npm run lint:gate',
      'npm test',
      'npm run licenses:check',
      'npm run build',
    ]) {
      expect(commands, `CI must run \`${required}\``).toContain(required);
    }
  });

  it('also gates the Python worker and the container configuration', () => {
    const ci = loadWorkflow('ci.yml');
    const jobs = ci.jobs ?? {};
    const commandsOf = (jobId: string) =>
      (jobs[jobId]?.steps ?? [])
        .map((step) => step.run ?? '')
        .join('\n');

    const worker = commandsOf('worker');
    expect(worker, 'the worker job must install its pinned lock').toContain('requirements.lock.txt');
    expect(worker, 'the worker job must lint').toContain('ruff check');
    expect(worker, 'the worker job must run pytest').toContain('pytest');
    // The worker must be *started* in CI and probed, not just unit-tested.
    expect(worker).toContain('python -m dubverse_worker');
    expect(worker).toContain('/health');
    expect(worker).toContain('/ready');

    const containers = commandsOf('container-config');
    expect(containers, 'compose/Dockerfiles must be validated').toContain('scripts/validate-containers.mjs');
  });

  it('declares a python version for the worker job', () => {
    const ci = loadWorkflow('ci.yml');
    const steps = (ci.jobs?.worker?.steps ?? []) as Array<{ uses?: string; with?: Record<string, unknown> }>;
    const setup = steps.find((step) => step.uses?.startsWith('actions/setup-python'));
    expect(setup, 'the worker job needs actions/setup-python').toBeTruthy();
    expect(String(setup?.with?.['python-version'])).toMatch(/^3\.\d+$/);
  });
});
