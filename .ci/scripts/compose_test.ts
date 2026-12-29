import {
  assertEquals,
  assertThrows,
} from "https://deno.land/std@0.147.0/testing/asserts.ts";
import { main } from "./compose.ts";

function compose(dir: string, generateName: unknown, spec = {}) {
  const input = dir + "/ci.yaml";
  const content = JSON.stringify({ metadata: { generateName }, spec });
  Deno.writeTextFileSync(input, JSON.stringify([{ content }]));
  main({
    input,
    output: dir + "/tekton",
    gitUrl: "https://github.com/example/repo",
    pr: {
      number: 1,
      user: "user",
      headOwner: "user",
      headRepo: "repo",
      headRef: "feature",
      baseOwner: "example",
      baseRepo: "repo",
      baseRef: "main",
    },
  });
}

Deno.test("reject invalid generateName before writing any manifests", () => {
  const dir = Deno.makeTempDirSync();
  try {
    for (
      const name of [
        undefined,
        123,
        ["a"],
        "",
        "../out-",
        "/tmp/out-",
        "a/b",
        "a\\b",
        "a\0b",
        "a\nb",
      ]
    ) {
      assertThrows(() => compose(dir, name), Error, "metadata.generateName");
      assertEquals(Array.from(Deno.readDirSync(dir), (f) => f.name), [
        "ci.yaml",
      ]);
    }
  } finally {
    Deno.removeSync(dir, { recursive: true });
  }
});

Deno.test("write all three manifests without following existing file symlinks", () => {
  const dir = Deno.makeTempDirSync();
  try {
    const output = dir + "/tekton";
    Deno.mkdirSync(output);
    Deno.writeTextFileSync(dir + "/outside", "unchanged");
    Deno.symlinkSync(dir + "/outside", output + "/ci.v2-trigger.yaml");
    compose(dir, "ci.v2-");
    assertEquals(Deno.readTextFileSync(dir + "/outside"), "unchanged");
    assertEquals(Array.from(Deno.readDirSync(output), (f) => f.name).sort(), [
      "ci.v2-pipeline-run.yaml",
      "ci.v2-trigger-template.yaml",
      "ci.v2-trigger.yaml",
    ]);
    for (const file of Deno.readDirSync(output)) {
      assertEquals(file.isFile, true);
    }
  } finally {
    Deno.removeSync(dir, { recursive: true });
  }
});

Deno.test("reject a symlink at the output directory", () => {
  const dir = Deno.makeTempDirSync();
  try {
    Deno.mkdirSync(dir + "/outside");
    Deno.symlinkSync(dir + "/outside", dir + "/tekton");
    assertThrows(() => compose(dir, "self-pipeline1-run-"), Error, "directory");
    assertEquals(Array.from(Deno.readDirSync(dir + "/outside")), []);
  } finally {
    Deno.removeSync(dir, { recursive: true });
  }
});

Deno.test("PR runs cannot select a publication account", () => {
  const dir = Deno.makeTempDirSync();
  try {
    const serviceAccountName = "tibuild-publisher";
    for (
      const spec of [
        { serviceAccountName },
        { taskRunTemplate: { serviceAccountName } },
        {
          taskRunSpecs: [{
            pipelineTaskName: "deliver-images",
            serviceAccountName,
          }],
        },
        { taskRunSpecs: [{ taskServiceAccountName: serviceAccountName }] },
      ]
    ) {
      assertThrows(
        () => compose(dir, "test-", spec),
        Error,
        "default service account",
      );
    }
    compose(dir, "test-", {
      taskRunTemplate: { serviceAccountName: "default" },
    });
  } finally {
    Deno.removeSync(dir, { recursive: true });
  }
});
