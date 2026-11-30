import { build } from "vite";
import { createHash } from "node:crypto";
import { readdir, readFile, writeFile, mkdir, mkdtemp, rm } from "node:fs/promises";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { tmpdir } from "node:os";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const output = resolve(root, "../static/clearcheck");
const checkOnly = process.argv.includes("--check");

async function files(directory) {
  const result = [];
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) result.push(...await files(path));
    else if (entry.isFile()) result.push(path);
  }
  return result.sort();
}

async function sourceDigest() {
  const inputs = ["index.html", "package.json", "package-lock.json", "vite.config.js", "tailwind.config.js", "postcss.config.js"];
  const paths = inputs.map((name) => join(root, name));
  for (const directory of ["src", "public", "scripts"]) paths.push(...await files(join(root, directory)));
  const hash = createHash("sha256");
  for (const path of paths.sort()) {
    hash.update(relative(root, path).replaceAll("\\", "/") + "\0");
    hash.update(await readFile(path));
    hash.update("\0");
  }
  return hash.digest("hex");
}

const temporary = checkOnly ? await mkdtemp(join(tmpdir(), "clearcheck-build-")) : null;
const destination = temporary || output;
try {
  await mkdir(destination, { recursive: true });
  await build({
    root,
    configFile: join(root, "vite.config.js"),
    build: { outDir: destination, emptyOutDir: true },
  });
  await writeFile(join(destination, "build-info.json"), JSON.stringify({
    product: "ClearCheck",
    source_directory: "clearcheck_frontend",
    source_sha256: await sourceDigest(),
    api_mode: "same-origin",
  }, null, 2) + "\n");
  if (checkOnly) {
    const expected = (await files(output)).map((path) => relative(output, path));
    const actual = (await files(destination)).map((path) => relative(destination, path));
    if (JSON.stringify(expected) !== JSON.stringify(actual)) throw new Error("Committed frontend build file list is stale; run npm run build.");
    for (const name of actual) {
      if (!(await readFile(join(destination, name))).equals(await readFile(join(output, name)))) {
        throw new Error(`Committed frontend build is stale: ${name}. Run npm run build.`);
      }
    }
    console.log("Committed ClearCheck build matches source byte-for-byte.");
  }
} finally {
  if (temporary) await rm(temporary, { recursive: true, force: true });
}
