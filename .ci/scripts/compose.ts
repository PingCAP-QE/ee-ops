import * as yaml from "https://deno.land/std@0.147.0/encoding/yaml.ts";
import * as flags from "https://deno.land/std@0.147.0/flags/mod.ts";
import * as path from "https://deno.land/std@0.147.0/path/mod.ts";

const DEFAULT_CI_MANIFEST_INPUT = "ci.yaml";
const DEFAULT_CI_MANIFEST_OUTPUT = "tekton";

interface ciFileBlob {
  file_sha: string;
  path: string;
  content: string;
}

interface prInfo {
  number: number;
  user: string;
  headOwner: string;
  headRepo: string;
  headRef: string;
  baseOwner: string;
  baseRepo: string;
  baseRef: string;
}

interface cliParams {
  gitUrl: string;
  input?: string; // default ci.yaml
  output?: string; // default tekton.yaml
  pr: prInfo;
}

interface pipelineRun {
  metadata: {
    generateName: string;
    [key: string]: any;
  };
  [key: string]: any;
}
interface triggerTemplate {
  kind: "TriggerTemplate";
  metadata: {
    name: string;
    [key: string]: any;
  };
  spec: { [key: string]: any };
  [key: string]: any;
}
interface trigger {
  kind: "Trigger";
  metadata: {
    name: string;
    [key: string]: any;
  };
  spec: { [key: string]: any };
  [key: string]: any;
}

function parseRepo(gitUrl: string): { repo: string; owner: string } {
  const [owner, repo] = new URL(gitUrl)
    .pathname
    .replace(/^(\/)/, "")
    .replace(/(\.git)$/, "")
    .split("/", 2);
  return { owner, repo };
}

function readManifest(path: string) {
  const content = Deno.readTextFileSync(path);
  return yaml.parse(content) as ciFileBlob[];
}

function composeTriggerTemplate(run: pipelineRun, pr: prInfo): triggerTemplate {
  const ret: triggerTemplate = {
    apiVersion: "triggers.tekton.dev/v1beta1",
    kind: "TriggerTemplate",
    metadata: {
      name: `${pr.baseOwner.toLowerCase()}-${pr.baseRepo}-pr-${pr.number}`,
      labels: {
        "type": "github-pr",
        "pr-num": `${pr.number}`,
        "pr-owner": pr.baseOwner,
        "pr-repo": pr.baseRepo,
      },
    },
    spec: {
      params: [
        {
          name: "git-url",
          description: "The git repository full url",
        },
        {
          name: "git-revision",
          default: "main",
          description: "The git revision",
        },
      ],
      resourcetemplates: [run],
    },
  };

  return ret;
}

function composeTrigger(templateName: string, pr: prInfo): trigger {
  const filter = `\
        header.match('X-GitHub-Event', 'pull_request') && \
        body.action in ['opened', 'synchronize'] && \
        body.pull_request.base.user.login == '${pr.baseOwner}' && \
        body.pull_request.base.repo.name == '${pr.baseRepo}' && \
        body.pull_request.number == ${pr.number}`;

  const ret: trigger = {
    apiVersion: "triggers.tekton.dev/v1beta1",
    kind: "Trigger",
    metadata: {
      name: `${pr.baseOwner.toLowerCase()}-${pr.baseRepo}-pr-${pr.number}`,
      labels: {
        // TODO(wuhuizuo): label value should be 63 characters or less.
        "type": "github-pr",
        "pr-num": `${pr.number}`,
        "pr-owner": pr.baseOwner,
        "pr-repo": pr.baseRepo,
      },
    },
    spec: {
      bindings: [{ ref: "github-pr" }],
      template: {
        ref: templateName,
      },
      interceptors: [{
        ref: { name: "cel" },
        params: [{ name: "filter", value: filter }],
      }],
    },
  };

  return ret;
}

function composePipelineRun(run: pipelineRun, pr: prInfo): pipelineRun {
  const ret = yaml.parse(yaml.stringify(run)) as pipelineRun;
  ret.metadata.name = run.metadata.generateName +
    (Math.random() + 1).toString(36).substring(7);
  ret.spec.params = [
    {
      name: "git-url",
      value: `https://github.com/${pr.headOwner}/${pr.headRepo}`,
    },
    { name: "git-revision", value: pr.headRef || "main" },
  ];

  return ret;
}

// Replace the directory entry instead of following an existing output symlink.
function writeManifest(output: string, filename: string, content: string) {
  const target = path.resolve(output, filename);
  if (path.dirname(target) !== path.resolve(output)) {
    throw new Error("Manifest must be a direct child of the output directory");
  }
  const temp = path.join(output, `.compose-${crypto.randomUUID()}`);
  Deno.writeTextFileSync(temp, content, { createNew: true });
  try {
    Deno.renameSync(temp, target);
  } catch (error) {
    Deno.removeSync(temp);
    throw error;
  }
}

// The listener creates runs on behalf of the submitter. PR manifests may
// only use the namespace default, including legacy and per-task overrides.
function checkIdentity(value: unknown) {
  if (value === null || typeof value !== "object") return;
  for (const [key, child] of Object.entries(value)) {
    if (
      ["serviceAccount", "serviceAccountName", "taskServiceAccountName"]
        .includes(key) &&
      child !== "default" && child !== ""
    ) {
      throw new Error("PR manifests may only use the default service account");
    }
    checkIdentity(child);
  }
}

export function main({
  input = DEFAULT_CI_MANIFEST_INPUT,
  output = DEFAULT_CI_MANIFEST_OUTPUT,
  gitUrl,
  pr,
}: cliParams) {
  const pipelines = readManifest(input);

  if (!pr.baseOwner || !pr.baseRepo) {
    const { owner, repo } = parseRepo(gitUrl);
    pr.baseOwner = owner;
    pr.baseRepo = repo;
  }
  pipelines.forEach((e) => {
    const ePipelineRun = yaml.parse(e.content) as pipelineRun;
    checkIdentity(ePipelineRun.spec);
    const prefix = ePipelineRun?.metadata?.generateName;
    if (typeof prefix !== "string" || !/^[a-z0-9][a-z0-9.-]*$/.test(prefix)) {
      throw new Error("Invalid PipelineRun metadata.generateName");
    }
    const eTriggerTemplate = composeTriggerTemplate(ePipelineRun, pr);
    const eTrigger = composeTrigger(eTriggerTemplate.metadata.name, pr);
    const ePipelineOnceRun = composePipelineRun(ePipelineRun, pr);
    console.log(ePipelineOnceRun);

    Deno.mkdirSync(output, { recursive: true });
    if (!Deno.lstatSync(output).isDirectory) {
      throw new Error("Manifest output must be a directory, not a symlink");
    }
    writeManifest(
      output,
      `${prefix}trigger-template.yaml`,
      yaml.stringify(eTriggerTemplate),
    );
    writeManifest(output, `${prefix}trigger.yaml`, yaml.stringify(eTrigger));
    writeManifest(
      output,
      `${prefix}pipeline-run.yaml`,
      yaml.stringify(ePipelineOnceRun),
    );
  });
}

if (import.meta.main) {
  const cliArgs = flags.parse(Deno.args) as cliParams;
  main(cliArgs);
  console.log("~~~~~~~~~~~end~~~~~~~~~~~~~~");
}
/**
 * FIXME: A bug in [octokit](https://github.com/octokit/octokit.j).
 * current I need call an `exit` at the end of deno script.
 * issue: https://github.com/octokit/octokit.js/issues/2079
 * working in progress: https://github.com/octokit/webhooks.js/pull/693
 */
//  Deno.exit(0);
