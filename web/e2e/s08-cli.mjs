import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { createServer } from "node:net";
import { mkdtemp, rm } from "node:fs/promises";
import { existsSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { chromium } from "playwright-core";

const require = createRequire(import.meta.url);
const scriptDirectory = path.dirname(fileURLToPath(import.meta.url));
const webRoot = path.resolve(scriptDirectory, "..");
const repositoryRoot = path.resolve(webRoot, "..");
const axePath = require.resolve("axe-core/axe.min.js");

function freePort() {
  return new Promise((resolve, reject) => {
    const server = createServer();
    server.unref();
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      assert(address !== null && typeof address !== "string");
      const port = address.port;
      server.close(() => resolve(port));
    });
  });
}

async function waitForHttp(url, processHandle, timeoutMs = 30_000) {
  const deadline = Date.now() + timeoutMs;
  let lastError = null;
  while (Date.now() < deadline) {
    if (processHandle.exitCode !== null) {
      throw new Error(`${processHandle.name} exited before ${url} became ready.\n${processHandle.logs()}`);
    }
    try {
      const response = await fetch(url);
      if (response.ok) return;
      lastError = new Error(`${url} returned HTTP ${response.status}`);
    } catch (error) {
      lastError = error;
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`${url} did not become ready: ${String(lastError)}\n${processHandle.logs()}`);
}

function startProcess(name, executable, arguments_, options) {
  const child = spawn(executable, arguments_, {
    ...options,
    stdio: ["ignore", "pipe", "pipe"],
    windowsHide: true,
  });
  const output = [];
  const remember = (chunk) => {
    output.push(chunk.toString());
    if (output.length > 200) output.shift();
  };
  child.stdout.on("data", remember);
  child.stderr.on("data", remember);
  return {
    child,
    name,
    get exitCode() {
      return child.exitCode;
    },
    logs() {
      return output.join("");
    },
  };
}

async function stopProcess(handle) {
  const child = handle?.child;
  if (child === undefined || child.exitCode !== null) return;
  if (process.platform === "win32") {
    await new Promise((resolve) => {
      const killer = spawn("taskkill.exe", ["/pid", String(child.pid), "/t", "/f"], {
        stdio: "ignore",
        windowsHide: true,
      });
      killer.once("exit", resolve);
      killer.once("error", resolve);
    });
    return;
  }
  child.kill("SIGTERM");
  await Promise.race([
    new Promise((resolve) => child.once("exit", resolve)),
    new Promise((resolve) => setTimeout(resolve, 3_000)),
  ]);
  if (child.exitCode === null) child.kill("SIGKILL");
}

function pythonExecutable() {
  const candidate =
    process.platform === "win32"
      ? path.join(repositoryRoot, ".venv", "Scripts", "python.exe")
      : path.join(repositoryRoot, ".venv", "bin", "python");
  if (!existsSync(candidate)) {
    throw new Error(`Expected the locked virtual environment at ${candidate}; run uv sync first.`);
  }
  return candidate;
}

function chromeExecutable() {
  const configured = process.env.S08_CHROME_PATH;
  const candidates = [
    configured,
    process.platform === "win32"
      ? "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"
      : undefined,
    process.platform === "win32"
      ? "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe"
      : undefined,
    process.platform === "darwin"
      ? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
      : undefined,
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
  ].filter(Boolean);
  const selected = candidates.find((candidate) => existsSync(candidate));
  if (selected === undefined) {
    throw new Error("Chrome was not found. Set S08_CHROME_PATH to an installed Chromium browser.");
  }
  return selected;
}

async function runAxe(page, label) {
  await page.addScriptTag({ path: axePath });
  const result = await page.evaluate(async () =>
    globalThis.axe.run(document, {
      runOnly: {
        type: "tag",
        values: ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"],
      },
    }),
  );
  assert.deepEqual(
    result.violations.map((violation) => ({
      id: violation.id,
      impact: violation.impact,
      nodes: violation.nodes.map((node) => node.target),
    })),
    [],
    `${label} accessibility violations`,
  );
  return result.passes.length;
}

async function acceptCurrentRevision(page) {
  const accept = page.getByRole("button", { name: "Accept", exact: true });
  await accept.waitFor();
  await accept.click();
  await page.getByRole("button", { name: "Accepted", exact: true }).waitFor();
}

async function main() {
  const stateRoot = await mkdtemp(path.join(tmpdir(), "melqivra-s08-cli-"));
  const apiPort = await freePort();
  const webPort = await freePort();
  const apiUrl = `http://127.0.0.1:${apiPort}`;
  const webUrl = `http://127.0.0.1:${webPort}`;
  const api = startProcess(
    "S08 acceptance API",
    pythonExecutable(),
    [
      path.join(repositoryRoot, "scripts", "s08_browser_demo.py"),
      "--host",
      "127.0.0.1",
      "--port",
      String(apiPort),
      "--state-root",
      stateRoot,
    ],
    { cwd: repositoryRoot },
  );
  const vite = startProcess(
    "Vite preview",
    process.execPath,
    [
      path.join(webRoot, "node_modules", "vite", "bin", "vite.js"),
      "--host",
      "127.0.0.1",
      "--port",
      String(webPort),
      "--strictPort",
    ],
    {
      cwd: webRoot,
      env: { ...process.env, VITE_API_PROXY_TARGET: apiUrl },
    },
  );

  let browser;
  const browserErrors = [];
  try {
    await Promise.all([
      waitForHttp(`${apiUrl}/healthz`, api),
      waitForHttp(`${webUrl}/`, vite),
    ]);
    browser = await chromium.launch({
      executablePath: chromeExecutable(),
      headless: true,
      args: ["--autoplay-policy=no-user-gesture-required"],
    });
    const context = await browser.newContext({
      viewport: { width: 1440, height: 1000 },
      reducedMotion: "reduce",
    });
    const page = await context.newPage();
    page.on("pageerror", (error) => browserErrors.push(error.message));
    page.on("console", (message) => {
      if (message.type() === "error") browserErrors.push(message.text());
    });

    await page.goto(webUrl, { waitUntil: "networkidle" });
    await page.getByText("Service connected", { exact: true }).waitFor();
    await page.keyboard.press("Tab");
    assert.equal(await page.locator(":focus").textContent(), "Skip to studio workspace");
    await page.keyboard.press("Enter");
    assert.equal(new URL(page.url()).hash, "#studio-workspace");

    const projectTitle = `S08 CLI acceptance ${Date.now()}`;
    await page.getByLabel("New project title").fill(projectTitle);
    await page.getByLabel("New project title").press("Enter");
    await page.getByRole("heading", { name: projectTitle, exact: true }).waitFor();

    const composer = page.getByLabel("Message the studio agent");
    await composer.fill("Create a deterministic instrumental plan for CLI acceptance.");
    await composer.press("Control+Enter");
    await page.getByText("I created a brief, blueprint, and generation plan as working revisions.", {
      exact: false,
    }).waitFor({ timeout: 20_000 });
    assert.equal(await page.getByRole("heading", { name: "Revision-backed diff" }).count(), 3);
    await page
      .getByText("This local acceptance flow uses deterministic CPU tones", { exact: false })
      .waitFor();

    const documents = page.getByRole("button", { name: "Documents", exact: true });
    await documents.focus();
    await page.keyboard.press("Enter");
    await page.getByRole("heading", { name: `${projectTitle} · Brief`, exact: true }).waitFor();
    await acceptCurrentRevision(page);

    await page.getByRole("button", { name: "Blueprint", exact: true }).click();
    await page.getByRole("heading", { name: `${projectTitle} · Blueprint`, exact: true }).waitFor();
    await acceptCurrentRevision(page);

    await page.getByRole("button", { name: "Generation plan", exact: true }).click();
    await page
      .getByRole("heading", { name: `${projectTitle} · Generation plan`, exact: true })
      .waitFor();
    await acceptCurrentRevision(page);

    await page.getByRole("button", { name: "Generate", exact: true }).click();
    await page.getByRole("heading", { name: "Immutable generation contract" }).waitFor();
    await page.getByText("fake_studio", { exact: true }).waitFor();
    await page.getByRole("button", { name: "Request approval", exact: true }).click();
    await page.getByRole("button", { name: "Approve exact contract", exact: true }).waitFor();
    await page.getByRole("button", { name: "Approve exact contract", exact: true }).click();
    await page.getByRole("button", { name: "Submit generation", exact: true }).waitFor();
    await page.getByRole("button", { name: "Submit generation", exact: true }).click();
    const jobDetail = page.locator(".job-detail");
    try {
      await jobDetail.getByText("succeeded", { exact: true }).waitFor({ timeout: 30_000 });
    } catch (error) {
      throw new Error(`Generation did not complete. Job detail: ${await jobDetail.textContent()}`, {
        cause: error,
      });
    }

    await page.getByRole("button", { name: "Refresh takes", exact: true }).click();
    await page.getByRole("heading", { name: "2 playable takes", exact: true }).waitFor();
    await page.locator("audio").nth(1).waitFor();
    assert.equal(await page.locator("audio").count(), 2);
    const audioSources = await page.locator("audio").evaluateAll((items) =>
      items.map((item) => item.getAttribute("src")),
    );
    assert(audioSources.every((source) => source?.startsWith("blob:")));
    const playback = await page.locator("audio").first().evaluate(async (audio) => {
      if (audio.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) {
        await new Promise((resolve, reject) => {
          const timeout = setTimeout(() => reject(new Error("audio readiness timed out")), 5_000);
          audio.addEventListener(
            "canplay",
            () => {
              clearTimeout(timeout);
              resolve();
            },
            { once: true },
          );
        });
      }
      await audio.play();
      await new Promise((resolve) => setTimeout(resolve, 1_000));
      const state = {
        currentTime: audio.currentTime,
        duration: audio.duration,
        paused: audio.paused,
        readyState: audio.readyState,
      };
      audio.pause();
      return state;
    });
    assert(
      playback.currentTime > 0 || !playback.paused,
      `native audio playback did not start: ${JSON.stringify(playback)}`,
    );
    const compareA = page.getByLabel("Compare A");
    const compareB = page.getByLabel("Compare B");
    assert.notEqual(await compareA.inputValue(), await compareB.inputValue());
    assert.equal(await page.getByText("Full provenance manifest", { exact: true }).count(), 2);

    const desktopAxePasses = await runAxe(page, "desktop completed workflow");
    await page.reload({ waitUntil: "networkidle" });
    await page.getByRole("heading", { name: "2 playable takes", exact: true }).waitFor();
    await page.locator(".job-detail").getByText("succeeded", { exact: true }).waitFor();
    await page.locator("audio").nth(1).waitFor();
    assert.equal(await page.locator("audio").count(), 2);

    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole("heading", { name: "2 playable takes", exact: true }).waitFor();
    const narrowLayout = await page.evaluate(() => ({
      viewportWidth: window.innerWidth,
      scrollWidth: document.documentElement.scrollWidth,
      offenders: [...document.querySelectorAll("body *")]
        .map((element) => {
          const rectangle = element.getBoundingClientRect();
          return {
            className: element.className,
            tagName: element.tagName,
            left: rectangle.left,
            right: rectangle.right,
            width: rectangle.width,
          };
        })
        .filter((item) => item.left < -1 || item.right > window.innerWidth + 1)
        .slice(0, 12),
    }));
    assert.equal(
      narrowLayout.scrollWidth <= narrowLayout.viewportWidth + 1,
      true,
      `narrow viewport overflow: ${JSON.stringify(narrowLayout)}`,
    );
    const narrowAxePasses = await runAxe(page, "narrow completed workflow");

    assert.deepEqual(browserErrors, [], "browser console/page errors");
    const result = {
      status: "passed",
      browser: await browser.version(),
      desktop_viewport: { width: 1440, height: 1000 },
      narrow_viewport: { width: 390, height: 844 },
      keyboard_navigation: "passed",
      chat_to_revision_flow: "passed",
      exact_approval_and_generation: "passed",
      playable_takes: 2,
      reload_recovery: "passed",
      horizontal_overflow: false,
      axe_desktop_passes: desktopAxePasses,
      axe_narrow_passes: narrowAxePasses,
      axe_violations: 0,
      browser_errors: 0,
      gpu_or_provider_activity: false,
    };
    process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
    await context.close();
  } finally {
    if (browser !== undefined) await browser.close();
    await Promise.all([stopProcess(vite), stopProcess(api)]);
    await rm(stateRoot, { recursive: true, force: true });
  }
}

main().catch((error) => {
  process.stderr.write(`${error.stack ?? error}\n`);
  process.exitCode = 1;
});
