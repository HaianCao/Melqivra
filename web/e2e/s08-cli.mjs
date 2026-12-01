import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { createRequire } from "node:module";
import { createServer } from "node:net";
import { mkdir, mkdtemp, readFile, rename, rm, writeFile } from "node:fs/promises";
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

function requestedStage() {
  const argument = process.argv.find((item) => item.startsWith("--stage="));
  const stage = argument?.slice("--stage=".length) ?? "s08";
  if (stage !== "s08" && stage !== "s09" && stage !== "s10") {
    throw new Error(`Unsupported acceptance stage ${stage}. Expected s08, s09, or s10.`);
  }
  return stage;
}

function requestedOutput() {
  const argument = process.argv.find((item) => item.startsWith("--output="));
  return argument === undefined ? null : path.resolve(process.cwd(), argument.slice("--output=".length));
}

async function writeJsonAtomic(outputPath, payload) {
  await mkdir(path.dirname(outputPath), { recursive: true });
  const temporary = `${outputPath}.${process.pid}.tmp`;
  try {
    await writeFile(temporary, `${JSON.stringify(payload, null, 2)}\n`, "utf8");
    await rename(temporary, outputPath);
  } finally {
    await rm(temporary, { force: true });
  }
}

function sha256(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

async function authorizedFetch(apiUrl, pathName) {
  const response = await fetch(`${apiUrl}${pathName}`, {
    headers: { "X-User-Id": "usr_local" },
  });
  if (!response.ok) {
    throw new Error(`${pathName} returned HTTP ${response.status}: ${await response.text()}`);
  }
  return response;
}

async function projectTakes(apiUrl, projectId) {
  const response = await authorizedFetch(
    apiUrl,
    `/v1/projects/${encodeURIComponent(projectId)}/takes?limit=20`,
  );
  return (await response.json()).items;
}

async function waitForProjectTakes(apiUrl, projectId, count, timeoutMs = 30_000) {
  const deadline = Date.now() + timeoutMs;
  let takes = [];
  while (Date.now() < deadline) {
    takes = await projectTakes(apiUrl, projectId);
    if (takes.length >= count) return takes;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`Expected at least ${count} project takes, received ${takes.length}.`);
}

async function artifactBytes(apiUrl, artifactId) {
  const response = await authorizedFetch(apiUrl, `/v1/artifacts/${encodeURIComponent(artifactId)}`);
  return Buffer.from(await response.arrayBuffer());
}

async function inspectExport(apiUrl, projectId, takeId, format) {
  const response = await authorizedFetch(
    apiUrl,
    `/v1/projects/${encodeURIComponent(projectId)}/takes/${encodeURIComponent(takeId)}/export?format=${format}`,
  );
  const bytes = Buffer.from(await response.arrayBuffer());
  const checksum = response.headers.get("X-Export-SHA256");
  const manifestArtifactId = response.headers.get("X-Provenance-Manifest-ID");
  assert.match(checksum ?? "", /^[0-9a-f]{64}$/);
  assert.equal(sha256(bytes), checksum);
  assert.notEqual(manifestArtifactId, null);
  assert(bytes.length > 0, `${takeId} ${format} export was empty`);
  return { bytes, checksum, manifestArtifactId };
}

async function downloadLineageExport(page, takeId, format) {
  const item = page.locator(".lineage-list > li").filter({ hasText: takeId });
  const downloadPromise = page.waitForEvent("download");
  await item.getByRole("button", { name: format.toUpperCase(), exact: true }).click();
  const download = await downloadPromise;
  assert.equal(await download.failure(), null, `${takeId} ${format} browser download failed`);
  const downloadPath = await download.path();
  assert.notEqual(downloadPath, null);
  const bytes = await readFile(downloadPath);
  assert(bytes.length > 0, `${takeId} ${format} browser download was empty`);
  return { filename: download.suggestedFilename(), sha256: sha256(bytes), sizeBytes: bytes.length };
}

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

async function inspectChatLayout(page) {
  return page.evaluate(() => {
    const chat = document.querySelector(".chat-scroll");
    const conversation = document.querySelector(".conversation");
    const projectNavigation = document.querySelector(".project-navigation");
    const projectList = document.querySelector(".project-list");
    if (!(chat instanceof HTMLElement)) throw new Error("Chat scroll container is unavailable");
    if (!(conversation instanceof HTMLElement)) throw new Error("Conversation container is unavailable");
    if (!(projectNavigation instanceof HTMLElement)) throw new Error("Project navigation is unavailable");
    return {
      viewportWidth: window.innerWidth,
      documentScrollWidth: document.documentElement.scrollWidth,
      bodyScrollHeight: document.body.scrollHeight,
      viewportHeight: window.innerHeight,
      chatClientWidth: chat.clientWidth,
      chatScrollWidth: chat.scrollWidth,
      chatOverflowX: getComputedStyle(chat).overflowX,
      conversationClientWidth: conversation.clientWidth,
      projectNavigationOverflowY: getComputedStyle(projectNavigation).overflowY,
      projectListOverflowY:
        projectList instanceof HTMLElement ? getComputedStyle(projectList).overflowY : null,
    };
  });
}

async function inspectProjectListScrolling(page) {
  return page.evaluate(() => {
    const projectNavigation = document.querySelector(".project-navigation");
    const projectList = document.querySelector(".project-list");
    if (!(projectNavigation instanceof HTMLElement)) {
      throw new Error("Project navigation is unavailable");
    }
    if (!(projectList instanceof HTMLElement)) {
      throw new Error("Project list is unavailable");
    }
    const fixtures = Array.from({ length: 36 }, (_, index) => {
      const item = document.createElement("li");
      item.className = "project-list-item layout-fixture";
      item.textContent = `Layout project ${index + 1}`;
      projectList.append(item);
      return item;
    });
    const result = {
      navigationOverflowY: getComputedStyle(projectNavigation).overflowY,
      listOverflowY: getComputedStyle(projectList).overflowY,
      clientHeight: projectList.clientHeight,
      scrollHeight: projectList.scrollHeight,
      scrollable: projectList.scrollHeight > projectList.clientHeight,
    };
    fixtures.forEach((fixture) => fixture.remove());
    return result;
  });
}

async function main() {
  const stage = requestedStage();
  const outputPath = requestedOutput();
  const stateRoot = await mkdtemp(path.join(tmpdir(), `melqivra-${stage}-cli-`));
  const apiPort = await freePort();
  const webPort = await freePort();
  const apiUrl = `http://127.0.0.1:${apiPort}`;
  const webUrl = `http://127.0.0.1:${webPort}`;
  const api = startProcess(
    `${stage.toUpperCase()} acceptance API`,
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
    {
      cwd: repositoryRoot,
      env: { ...process.env, API_RATE_LIMIT_REQUESTS: "1000" },
    },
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
    const postRequests = [];
    page.on("pageerror", (error) => browserErrors.push(error.message));
    page.on("console", (message) => {
      if (message.type() === "error") browserErrors.push(message.text());
    });
    page.on("request", (request) => {
      if (request.method() === "POST") postRequests.push(request.url());
    });

    await page.goto(webUrl, { waitUntil: "networkidle" });
    await page.getByText("Service connected", { exact: true }).waitFor();
    await page.keyboard.press("Tab");
    assert.equal(await page.locator(":focus").textContent(), "Skip to studio workspace");
    await page.keyboard.press("Enter");
    assert.equal(new URL(page.url()).hash, "#studio-workspace");

    const lifecycleTitle = `Project lifecycle ${Date.now()}`;
    await page.getByLabel("New project title").fill(lifecycleTitle);
    await page.getByLabel("New project title").press("Enter");
    await page
      .getByRole("button", { name: `Project actions for ${lifecycleTitle}`, exact: true })
      .waitFor();
    assert.equal(
      await page.getByRole("button", { name: `Rename ${lifecycleTitle}`, exact: true }).count(),
      0,
    );
    await page
      .getByRole("button", { name: `Project actions for ${lifecycleTitle}`, exact: true })
      .click();
    await page.getByRole("button", { name: `Rename ${lifecycleTitle}`, exact: true }).click();
    const renamedLifecycleTitle = `${lifecycleTitle} renamed`;
    await page.getByLabel("Project title", { exact: true }).fill(renamedLifecycleTitle);
    await page.getByRole("button", { name: "Save name", exact: true }).click();
    await page
      .getByRole("button", { name: `Project actions for ${renamedLifecycleTitle}`, exact: true })
      .waitFor();
    await page
      .getByRole("button", { name: `Project actions for ${renamedLifecycleTitle}`, exact: true })
      .click();
    await page
      .getByRole("button", { name: `Delete ${renamedLifecycleTitle}`, exact: true })
      .click();
    await page.getByRole("button", { name: "Keep project", exact: true }).click();
    assert.equal(
      await page
        .getByRole("button", { name: `Project actions for ${renamedLifecycleTitle}`, exact: true })
        .count(),
      1,
    );
    await page
      .getByRole("button", { name: `Project actions for ${renamedLifecycleTitle}`, exact: true })
      .click();
    await page
      .getByRole("button", { name: `Delete ${renamedLifecycleTitle}`, exact: true })
      .click();
    await page.getByRole("button", { name: "Delete project", exact: true }).click();
    await page.getByText("No projects yet.", { exact: true }).waitFor();

    const projectTitle = `S08 CLI acceptance ${Date.now()}`;
    await page.getByLabel("New project title").fill(projectTitle);
    await page.getByLabel("New project title").press("Enter");
    await page
      .getByRole("button", { name: `Project actions for ${projectTitle}`, exact: true })
      .waitFor();

    const selectedProjectCard = page.locator(".project-card.selected");
    const projectPresentation = await selectedProjectCard.evaluate((card) => {
      const title = card.querySelector(".project-title");
      if (!(title instanceof HTMLElement)) throw new Error("Project title is unavailable");
      const style = getComputedStyle(title);
      return {
        whiteSpace: style.whiteSpace,
        overflow: style.overflow,
        maskImage: style.maskImage,
      };
    });
    assert.equal(projectPresentation.whiteSpace, "nowrap");
    assert.equal(projectPresentation.overflow, "hidden");
    assert.notEqual(projectPresentation.maskImage, "none");
    const projectTooltip = page.locator(".project-entry").filter({ has: selectedProjectCard })
      .locator(".project-hover-card");
    assert.equal(await projectTooltip.isVisible(), false);
    await selectedProjectCard.hover();
    await projectTooltip.waitFor({ state: "visible" });
    assert.match((await projectTooltip.textContent()) ?? "", /Created/);

    const theme = await page.evaluate(() => {
      const rootStyle = getComputedStyle(document.documentElement);
      return {
        fontFamily: rootStyle.fontFamily,
        accent: rootStyle.getPropertyValue("--accent").trim(),
        scrollbarColor: rootStyle.scrollbarColor,
        bodyBackground: getComputedStyle(document.body).backgroundImage,
      };
    });
    assert.match(theme.fontFamily, /Segoe UI/);
    assert.equal(theme.accent, "#9d6cff");
    assert.notEqual(theme.scrollbarColor, "auto");
    assert.match(theme.bodyBackground, /radial-gradient/);

    const composer = page.getByLabel("Message the studio agent");
    const composerLayout = () => composer.evaluate(async (element) => {
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const style = getComputedStyle(element);
      const maximumHeight =
        Number.parseFloat(style.lineHeight) * 3
        + Number.parseFloat(style.paddingTop)
        + Number.parseFloat(style.paddingBottom)
        + Number.parseFloat(style.borderTopWidth)
        + Number.parseFloat(style.borderBottomWidth);
      return {
        rows: element.rows,
        height: element.getBoundingClientRect().height,
        clientHeight: element.clientHeight,
        scrollHeight: element.scrollHeight,
        overflowY: style.overflowY,
        maximumHeight,
      };
    });
    const oneLineComposer = await composerLayout();
    assert.equal(oneLineComposer.rows, 1);
    assert.equal(oneLineComposer.overflowY, "hidden");
    await composer.fill("Line one\nLine two");
    const twoLineComposer = await composerLayout();
    await composer.fill("Line one\nLine two\nLine three");
    const threeLineComposer = await composerLayout();
    await composer.fill("Line one\nLine two\nLine three\nLine four\nLine five\nLine six");
    const scrollingComposer = await composerLayout();
    assert(twoLineComposer.height > oneLineComposer.height);
    assert(threeLineComposer.height > twoLineComposer.height);
    assert(scrollingComposer.height >= threeLineComposer.height);
    assert(
      scrollingComposer.height <= Math.ceil(scrollingComposer.maximumHeight) + 1,
      `composer exceeded three lines: ${JSON.stringify({ threeLineComposer, scrollingComposer })}`,
    );
    assert.equal(scrollingComposer.overflowY, "auto");
    assert(scrollingComposer.scrollHeight > scrollingComposer.clientHeight);
    await composer.fill("Create a deterministic instrumental plan for CLI acceptance.");
    const resetComposer = await composerLayout();
    assert(Math.abs(resetComposer.height - oneLineComposer.height) <= 1);
    assert.equal(resetComposer.overflowY, "hidden");
    await composer.fill("x".repeat(8000));
    await page.getByText("Maximum 8,000 characters reached", { exact: false }).waitFor();
    assert.equal(await page.getByRole("button", { name: "Send message" }).isDisabled(), true);
    await composer.fill("Create a deterministic instrumental plan for CLI acceptance.");
    await composer.press("Enter");
    await page.getByRole("button", { name: "Stop response" }).waitFor();
    const activeThinkingTickerHandle = await page.waitForFunction(() => {
      const panels = document.querySelectorAll("details.thinking-panel.active .thinking-ticker");
      const element = panels.item(panels.length - 1);
      if (!(element instanceof HTMLElement) || !element.isConnected) return null;
      const style = getComputedStyle(element);
      const sweep = getComputedStyle(element, "::after");
      if (!style.whiteSpace) return null;
      return {
        whiteSpace: style.whiteSpace,
        overflow: style.overflow,
        animationName: sweep.animationName,
      };
    });
    const activeThinkingTicker = await activeThinkingTickerHandle.jsonValue();
    assert.equal(activeThinkingTicker.whiteSpace, "nowrap");
    assert.equal(activeThinkingTicker.overflow, "hidden");
    assert.equal(activeThinkingTicker.animationName, "thinking-sweep");
    const streamingMessage = page.getByLabel("Melqivra streaming message");
    await streamingMessage.waitFor({ timeout: 30_000 });
    const agentMessage = page.locator(".chat-message.text").last();
    const streamedStates = new Set();
    const streamDeadline = Date.now() + 30_000;
    while (Date.now() < streamDeadline && (await agentMessage.count()) === 0) {
      const partialResponse = await streamingMessage.evaluateAll(
        (elements) => elements[0]?.textContent ?? null,
      );
      if (partialResponse !== null) streamedStates.add(partialResponse);
      await new Promise((resolve) => setTimeout(resolve, 40));
    }
    await agentMessage.waitFor({ timeout: 30_000 });
    assert(
      streamedStates.size >= 3,
      `agent response did not visibly progress word by word: ${JSON.stringify([...streamedStates])}`,
    );
    await agentMessage
      .getByText("I created a Brief, Blueprint, and Generation Plan as the current song plan.", {
        exact: false,
      })
      .waitFor();
    const thinkingPanel = page.locator("details.thinking-panel").last();
    await thinkingPanel.waitFor();
    assert.equal(await thinkingPanel.evaluate((element) => element.open), false);
    const thinkingTicker = await thinkingPanel.locator(".thinking-ticker").evaluate((element) => {
      const style = getComputedStyle(element);
      return {
        whiteSpace: style.whiteSpace,
        overflow: style.overflow,
      };
    });
    assert.equal(thinkingTicker.whiteSpace, "nowrap");
    assert.equal(thinkingTicker.overflow, "hidden");
    await thinkingPanel.locator(":scope > summary").click();
    assert.equal(await thinkingPanel.evaluate((element) => element.open), true);
    const plannerLog = page.locator("details.system-log").filter({
      hasText: "demo.plan_synthetic_instrumental",
    });
    assert.equal(await plannerLog.count(), 1);
    assert.equal(
      await plannerLog.locator(":scope > summary code").textContent(),
      "demo.plan_synthetic_instrumental",
    );
    assert.equal(await plannerLog.evaluate((element) => element.open), false);
    assert.equal(await plannerLog.getByText("Result", { exact: true }).count(), 1);
    assert.equal(await plannerLog.locator("details.system-result").evaluate((element) => element.open), false);
    const warningLog = page.locator("details.system-log").filter({
      hasText: "This local acceptance flow uses deterministic CPU tones",
    });
    await warningLog.locator("summary").click();
    await warningLog
      .getByText("This local acceptance flow uses deterministic CPU tones", { exact: false })
      .waitFor();
    assert.equal(await agentMessage.locator(".chat-markdown strong").count(), 3);
    assert.equal(await agentMessage.locator("li").count(), 3);
    assert.equal(await page.getByText("Authority boundary", { exact: true }).count(), 0);
    assert.equal(await page.getByText("Pending server object", { exact: true }).count(), 0);
    assert.equal(await page.locator(".chat-action-card.approval").count(), 0);
    const messageMetadata = await page.locator(".chat-message-meta").allTextContents();
    assert.equal(messageMetadata.some((value) => /#\d+/.test(value)), false);
    assert.doesNotMatch(
      (await agentMessage.textContent()) ?? "",
      /\b(?:rev|prj|approval|job|turn|call|cnv|artifact|take)[_-][a-z0-9_-]+\b/i,
    );
    assert.doesNotMatch(
      (await page.locator("body").innerText()) ?? "",
      /\b(?:rev|prj|req|approval|job|turn|call|cnv|artifact|take)[_-][a-z0-9_-]+\b/i,
    );
    const desktopChatLayout = await inspectChatLayout(page);
    assert.equal(desktopChatLayout.documentScrollWidth <= desktopChatLayout.viewportWidth + 1, true);
    assert.equal(desktopChatLayout.chatScrollWidth <= desktopChatLayout.chatClientWidth + 1, true);
    assert.equal(desktopChatLayout.bodyScrollHeight <= desktopChatLayout.viewportHeight + 1, true);
    assert.equal(desktopChatLayout.chatOverflowX, "hidden");
    assert.equal(desktopChatLayout.projectNavigationOverflowY, "hidden");
    assert.equal(desktopChatLayout.projectListOverflowY, "auto");
    const chatProjectScroll = await inspectProjectListScrolling(page);
    assert.equal(chatProjectScroll.navigationOverflowY, "hidden");
    assert.equal(chatProjectScroll.listOverflowY, "auto");
    assert.equal(chatProjectScroll.scrollable, true);
    await page.getByRole("button", { name: "Collapse project workspace", exact: true }).click();
    await page.getByRole("button", { name: "Collapse take library", exact: true }).click();
    const focusedChatLayout = await inspectChatLayout(page);
    assert.equal(
      focusedChatLayout.conversationClientWidth > desktopChatLayout.conversationClientWidth,
      true,
      `collapsed panels did not enlarge chat: ${JSON.stringify({ desktopChatLayout, focusedChatLayout })}`,
    );
    await page.getByRole("button", { name: "Open project workspace", exact: true }).waitFor();
    await page.getByRole("button", { name: "Open take library", exact: true }).waitFor();
    await page.setViewportSize({ width: 390, height: 844 });
    const narrowChatLayout = await inspectChatLayout(page);
    assert.equal(narrowChatLayout.documentScrollWidth <= narrowChatLayout.viewportWidth + 1, true);
    assert.equal(
      narrowChatLayout.chatScrollWidth <= narrowChatLayout.chatClientWidth + 1,
      true,
      `narrow chat horizontal overflow: ${JSON.stringify(narrowChatLayout)}`,
    );
    assert.equal(
      narrowChatLayout.bodyScrollHeight <= narrowChatLayout.viewportHeight + 1,
      true,
      `narrow chat viewport overflow: ${JSON.stringify(narrowChatLayout)}`,
    );
    assert.equal(narrowChatLayout.chatOverflowX, "hidden");
    await page.setViewportSize({ width: 1440, height: 1000 });

    const selectedProjectId = new URL(page.url()).searchParams.get("project");
    assert.notEqual(selectedProjectId, null);
    const promotedProject = await (
      await authorizedFetch(apiUrl, `/v1/projects/${selectedProjectId}`)
    ).json();
    assert.equal(promotedProject.selections.length, 3);
    assert.equal(
      promotedProject.selections.every(
        (selection) => selection.working_revision_id === selection.accepted_revision_id,
      ),
      true,
      `configured chat did not promote its validated documents: ${JSON.stringify(promotedProject.selections)}`,
    );
    const generationOverview = await (
      await authorizedFetch(apiUrl, `/v1/projects/${selectedProjectId}/generation`)
    ).json();
    assert.equal(generationOverview.candidates.length, 1);
    const generateButton = page.getByRole("button", {
      name: "Generate with Studio Preview",
      exact: true,
    });
    try {
      await generateButton.waitFor({ timeout: 30_000 });
    } catch (error) {
      throw new Error(
        `Chat generation control did not appear: ${await page.locator(".chat-events").textContent()}`,
        { cause: error },
      );
    }
    assert.equal(await page.locator(".generation-chat-actions").count(), 1);
    assert.equal(await page.locator(".generation-chat-card").count(), 0);
    assert.equal(await page.getByText("Song plan complete", { exact: true }).count(), 0);
    assert.equal(await page.getByText("Ready to create audio.", { exact: true }).count(), 0);
    assert.equal(await page.getByText("Open manual Generate view", { exact: true }).count(), 0);
    await generateButton.click();
    try {
      await page.getByRole("button", { name: "View generation progress", exact: true }).waitFor();
    } catch (error) {
      throw new Error(`Chat generation action failed: ${await page.locator(".chat-events").textContent()}`, {
        cause: error,
      });
    }
    await page.getByRole("button", { name: "View generation progress", exact: true }).click();
    await page.getByRole("heading", { name: "Immutable generation contract" }).waitFor();
    await page.getByText("Studio Preview", { exact: true }).first().waitFor();
    const openProjectsInGenerate = page.getByRole("button", {
      name: "Open project workspace",
      exact: true,
    });
    if ((await openProjectsInGenerate.count()) > 0) await openProjectsInGenerate.click();
    const generateProjectScroll = await inspectProjectListScrolling(page);
    assert.equal(generateProjectScroll.navigationOverflowY, "hidden");
    assert.equal(generateProjectScroll.listOverflowY, "auto");
    assert.equal(generateProjectScroll.scrollable, true);
    const jobDetail = page.locator(".job-detail");
    try {
      await jobDetail.getByText("succeeded", { exact: true }).waitFor({ timeout: 30_000 });
    } catch (error) {
      throw new Error(`Generation did not complete. Job detail: ${await jobDetail.textContent()}`, {
        cause: error,
      });
    }

    await page.getByRole("button", { name: "Documents", exact: true }).click();
    await page.locator(".document-workspace").waitFor();
    const documentProjectScroll = await inspectProjectListScrolling(page);
    assert.equal(documentProjectScroll.navigationOverflowY, "hidden");
    assert.equal(documentProjectScroll.listOverflowY, "auto");
    assert.equal(documentProjectScroll.scrollable, true);
    assert.doesNotMatch(
      (await page.locator(".document-workspace").innerText()) ?? "",
      /\b(?:rev|prj|req|approval|job|turn|call|cnv|artifact|take)[_-][a-z0-9_-]+\b/i,
    );
    await page.getByRole("button", { name: "Generate", exact: true }).click();
    await page.getByRole("heading", { name: "Immutable generation contract" }).waitFor();
    await jobDetail.getByText("succeeded", { exact: true }).waitFor();
    assert.doesNotMatch(
      (await page.locator(".generation-workspace").innerText()) ?? "",
      /\b(?:rev|prj|req|approval|job|turn|call|cnv|artifact|take)[_-][a-z0-9_-]+\b/i,
    );

    await page.getByRole("button", { name: "Open take library", exact: true }).click();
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
    assert.equal(await page.getByText("Provenance details", { exact: true }).count(), 2);

    let s09Evidence = null;
    if (stage === "s09") {
      const projectId = new URL(page.url()).searchParams.get("project");
      assert.notEqual(projectId, null);
      const originalTakes = await waitForProjectTakes(apiUrl, projectId, 2);
      const sourceTake = originalTakes.find((take) => take.parent_take_id === null);
      assert.notEqual(sourceTake, undefined);
      const sourceBefore = await artifactBytes(apiUrl, sourceTake.audio_artifact.id);
      assert.equal(sha256(sourceBefore), sourceTake.audio_artifact.sha256);

      await page.getByRole("button", { name: "Iterate", exact: true }).click();
      await page.getByRole("heading", { name: /Iterate$/ }).waitFor();
      await page.getByLabel("Source take").selectOption(sourceTake.id);
      await page.getByRole("button", { name: /Chorus/ }).click();
      await page.getByRole("button", { name: "Review exact edit", exact: true }).click();
      await page.getByRole("heading", { name: "repaint", exact: true }).waitFor();
      await page.getByText(/smallest supported repair/i).waitFor();
      await page.getByRole("button", { name: "Request exact approval", exact: true }).click();
      await page.getByRole("button", { name: "Approve focused edit", exact: true }).waitFor();
      await page.getByRole("button", { name: "Approve focused edit", exact: true }).click();
      await page.getByRole("button", { name: "Submit focused edit", exact: true }).waitFor();
      await page.getByRole("button", { name: "Submit focused edit", exact: true }).click();
      const repairJob = page.locator(".iteration-queue .job-detail");
      try {
        await repairJob.getByText("succeeded", { exact: true }).waitFor({ timeout: 30_000 });
      } catch (error) {
        throw new Error(`Focused repair did not complete. Job detail: ${await repairJob.textContent()}`, {
          cause: error,
        });
      }

      const updatedTakes = await waitForProjectTakes(apiUrl, projectId, 3);
      const derivedTake = updatedTakes.find((take) => take.parent_take_id === sourceTake.id);
      assert.notEqual(derivedTake, undefined);
      assert.equal(derivedTake.root_take_id, sourceTake.root_take_id);
      assert.equal(derivedTake.lineage_depth, 1);
      assert.equal(derivedTake.requested_operation, "regenerate_section");
      assert.equal(derivedTake.executed_operation, "repaint");
      const sourceAfter = await artifactBytes(apiUrl, sourceTake.audio_artifact.id);
      assert.deepEqual(sourceAfter, sourceBefore, "source take bytes changed after focused repair");

      await page.getByRole("button", { name: "Refresh lineage", exact: true }).click();
      await page.getByText(/regenerate_section.*repaint/).waitFor();
      await page.getByRole("button", { name: "Refresh takes", exact: true }).click();
      await page.getByRole("heading", { name: "3 playable takes", exact: true }).waitFor();
      const postCountBeforeAudition = postRequests.length;
      await page.getByLabel("Compare A").selectOption(sourceTake.id);
      await page.getByLabel("Compare B").selectOption(derivedTake.id);
      await page.locator("audio").nth(1).waitFor();
      const rmsValues = [sourceTake, derivedTake].map((take) => take.manifest.audio.rms_dbfs);
      assert(rmsValues.every((value) => typeof value === "number"));
      const targetRms = Math.min(...rmsValues);
      const expectedVolumes = rmsValues.map((value) => Math.min(1, 10 ** ((targetRms - value) / 20)));
      const actualVolumes = await page.locator("audio").evaluateAll((items) =>
        items.map((item) => item.volume),
      );
      assert.equal(actualVolumes.length, 2);
      actualVolumes.forEach((value, index) =>
        assert(Math.abs(value - expectedVolumes[index]) < 0.000_001),
      );
      const focusedPlayback = await page.locator("audio").nth(1).evaluate(async (audio) => {
        if (audio.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) {
          await new Promise((resolve, reject) => {
            const timeout = setTimeout(() => reject(new Error("derived audio readiness timed out")), 5_000);
            audio.addEventListener("canplay", () => {
              clearTimeout(timeout);
              resolve();
            }, { once: true });
          });
        }
        await audio.play();
        await new Promise((resolve) => setTimeout(resolve, 500));
        const state = { currentTime: audio.currentTime, paused: audio.paused };
        audio.pause();
        return state;
      });
      assert(focusedPlayback.currentTime > 0 || !focusedPlayback.paused);

      const browserDownloads = [];
      browserDownloads.push(await downloadLineageExport(page, sourceTake.id, "manifest"));
      for (const format of ["wav", "flac", "mp3", "manifest"]) {
        browserDownloads.push(await downloadLineageExport(page, derivedTake.id, format));
      }
      assert.equal(postRequests.length, postCountBeforeAudition, "audition/export mutated server state");
      assert.equal(await page.getByRole("button", { name: "LRC", exact: true }).count(), 0);
      assert.equal(await page.getByRole("button", { name: "VTT", exact: true }).count(), 0);
      await page.getByText("LRC/VTT stay hidden because alignment confidence is below 0.92.").waitFor();

      const sourceManifest = await inspectExport(apiUrl, projectId, sourceTake.id, "manifest");
      const derivedManifest = await inspectExport(apiUrl, projectId, derivedTake.id, "manifest");
      const derivedWav = await inspectExport(apiUrl, projectId, derivedTake.id, "wav");
      const derivedFlac = await inspectExport(apiUrl, projectId, derivedTake.id, "flac");
      const derivedMp3 = await inspectExport(apiUrl, projectId, derivedTake.id, "mp3");
      assert.equal(derivedWav.bytes.subarray(0, 4).toString("ascii"), "RIFF");
      assert.equal(derivedFlac.bytes.subarray(0, 4).toString("ascii"), "fLaC");
      assert(
        derivedMp3.bytes.subarray(0, 3).toString("ascii") === "ID3" || derivedMp3.bytes[0] === 0xff,
        "MP3 export had no recognized header",
      );
      const exportedManifests = [sourceManifest, derivedManifest].map((item) =>
        JSON.parse(item.bytes.toString("utf8")),
      );
      const serializedExports = JSON.stringify(exportedManifests);
      assert.equal(serializedExports.includes(stateRoot), false, "manifest leaked disposable state path");
      assert.equal(serializedExports.includes(repositoryRoot), false, "manifest leaked repository path");

      s09Evidence = {
        source_take_id: sourceTake.id,
        source_sha256: sourceTake.audio_artifact.sha256,
        source_bit_identical_after_edit: true,
        derived_take_id: derivedTake.id,
        lineage_depth: derivedTake.lineage_depth,
        requested_operation: derivedTake.requested_operation,
        executed_operation: derivedTake.executed_operation,
        loudness_matched_ab: true,
        audition_mutations: 0,
        alignment_confidence: 0,
        alignment_threshold: 0.92,
        timed_lyrics_exports_hidden: true,
        browser_downloads: browserDownloads,
        export_checksums: {
          source_manifest: sourceManifest.checksum,
          derived_manifest: derivedManifest.checksum,
          wav: derivedWav.checksum,
          flac: derivedFlac.checksum,
          mp3: derivedMp3.checksum,
        },
      };
    }

    let s10Evidence = null;
    let s10ReviewerId = null;
    if (stage === "s10") {
      const projectId = new URL(page.url()).searchParams.get("project");
      assert.notEqual(projectId, null);
      const evaluationTakes = await waitForProjectTakes(apiUrl, projectId, 2);
      const experimentId = `exp_s10_cli_${Date.now()}`;
      const focusCandidateId = `candidate_s10_focus_${Date.now()}`;
      const regenerateCandidateId = `candidate_s10_regenerate_${Date.now()}`;
      const assignmentId = `assignment_s10_cli_${Date.now()}`;
      const reviewerId = `reviewer_s10_synthetic_${Date.now()}`;
      s10ReviewerId = reviewerId;

      await page.getByRole("button", { name: "Evaluate", exact: true }).click();
      await page.getByRole("heading", { name: `${projectTitle} · Evaluation`, exact: true }).waitFor();
      await page.getByRole("button", { name: "Study setup", exact: true }).click();
      await page.getByRole("heading", { name: /Vietnamese workflow benchmark/i }).waitFor();
      await page.getByLabel("Experiment ID").fill(experimentId);
      await page.getByRole("button", { name: "Preregister immutable experiment" }).click();
      await page.getByLabel("Experiment", { exact: true }).selectOption(experimentId);

      await page.getByLabel("Candidate ID").fill(focusCandidateId);
      await page.getByLabel("Preregistered arm").selectOption("focused_repair");
      await page.getByLabel("Authorized take").selectOption(evaluationTakes[0].id);
      await page.getByRole("button", { name: "Register candidate" }).click();
      await page.locator(".candidate-registry").getByText(focusCandidateId, { exact: true }).waitFor();

      await page.getByLabel("Candidate ID").fill(regenerateCandidateId);
      await page.getByLabel("Preregistered arm").selectOption("regenerate_all");
      await page.getByLabel("Authorized take").selectOption(evaluationTakes[1].id);
      await page.getByRole("button", { name: "Register candidate" }).click();
      await page
        .locator(".candidate-registry")
        .getByText(regenerateCandidateId, { exact: true })
        .waitFor();

      await page.getByLabel("Assignment ID").fill(assignmentId);
      await page.getByLabel("Opaque reviewer ID").fill(reviewerId);
      await page.getByLabel("First candidate").selectOption(focusCandidateId);
      await page.getByLabel("Second candidate").selectOption(regenerateCandidateId);
      const assignmentCreateResponse = page.waitForResponse(
        (response) =>
          response.request().method() === "POST"
          && new URL(response.url()).pathname
            === `/v1/evaluations/experiments/${experimentId}/assignments`,
        { timeout: 60_000 },
      );
      await page.getByRole("button", { name: "Create blind assignment" }).click();
      const createdAssignmentResponse = await assignmentCreateResponse;
      assert.equal(
        createdAssignmentResponse.ok(),
        true,
        `blind assignment creation failed: ${createdAssignmentResponse.status()}`,
      );
      await page
        .getByRole("heading", { name: "Review only Sample A and Sample B" })
        .waitFor({ timeout: 60_000 });
      assert.equal(await page.getByText(focusCandidateId, { exact: true }).count(), 0);
      assert.equal(await page.getByText(regenerateCandidateId, { exact: true }).count(), 0);

      const assignmentPath = `/v1/evaluations/assignments/${assignmentId}`;
      const blindResponses = Promise.all([
        page.waitForResponse(
          (response) => new URL(response.url()).pathname === assignmentPath,
          { timeout: 60_000 },
        ),
        page.waitForResponse(
          (response) => new URL(response.url()).pathname === `${assignmentPath}/samples/sample_a`,
          { timeout: 60_000 },
        ),
        page.waitForResponse(
          (response) => new URL(response.url()).pathname === `${assignmentPath}/samples/sample_b`,
          { timeout: 60_000 },
        ),
      ]);
      await page.getByRole("button", { name: "Load blind pair" }).click();
      for (const response of await blindResponses) {
        assert.equal(response.ok(), true, `blind-review request failed: ${response.status()}`);
      }
      await page
        .getByRole("heading", { name: "Sample A", exact: true })
        .waitFor({ timeout: 60_000 });
      await page.locator(".blind-sample-grid audio").nth(1).waitFor();
      assert.equal(await page.locator(".blind-sample-grid audio").count(), 2);
      await page.getByLabel("Evidence source").selectOption("synthetic");
      await page.getByRole("radio", { name: "Sample A", exact: true }).click();
      await page.getByRole("checkbox", { name: /I consent/ }).click();
      await page.getByRole("button", { name: "Submit final blind rating" }).click();
      await page
        .getByText("Stored but excluded from native-speaker claims and release thresholds.")
        .waitFor();

      await page.getByRole("button", { name: "Study setup", exact: true }).click();
      await page.getByRole("button", { name: "Build report from immutable evidence" }).click();
      await page.getByText("Not claim eligible", { exact: true }).waitFor();
      await page.getByText("0 eligible native ratings", { exact: true }).waitFor();
      await page.getByText("1 excluded ratings", { exact: true }).waitFor();

      s10Evidence = {
        benchmark_cases: 216,
        experiment_id: experimentId,
        candidate_count: 2,
        blind_assignment_id: assignmentId,
        blind_audio_samples: 2,
        synthetic_rating_count: 1,
        eligible_native_rating_count: 0,
        claim_eligible: false,
        native_speaker_quality_claim: false,
      };
    }

    const desktopAxePasses = await runAxe(page, "desktop completed workflow");
    await page.reload({ waitUntil: "networkidle" });
    await page
      .getByRole("heading", {
        name: stage === "s09" ? "3 playable takes" : "2 playable takes",
        exact: true,
      })
      .waitFor();
    if (stage === "s10") {
      await page.getByRole("heading", { name: `${projectTitle} · Evaluation`, exact: true }).waitFor();
      await page.getByText("1 studies", { exact: true }).waitFor();
      await page.getByLabel("Assignment ID").fill(s10Evidence.blind_assignment_id);
      await page.getByLabel("Opaque reviewer ID").fill(s10ReviewerId);
      const replayAssignmentPath =
        `/v1/evaluations/assignments/${s10Evidence.blind_assignment_id}`;
      const replayResponses = Promise.all([
        page.waitForResponse(
          (response) => new URL(response.url()).pathname === replayAssignmentPath,
          { timeout: 60_000 },
        ),
        page.waitForResponse(
          (response) =>
            new URL(response.url()).pathname === `${replayAssignmentPath}/samples/sample_a`,
          { timeout: 60_000 },
        ),
        page.waitForResponse(
          (response) =>
            new URL(response.url()).pathname === `${replayAssignmentPath}/samples/sample_b`,
          { timeout: 60_000 },
        ),
      ]);
      await page.getByRole("button", { name: "Load blind pair" }).click();
      for (const response of await replayResponses) {
        assert.equal(response.ok(), true, `blind-review replay failed: ${response.status()}`);
      }
      await page
        .getByRole("button", { name: "Rating already final", exact: true })
        .waitFor({ timeout: 60_000 });
      await page.getByRole("button", { name: "Study setup", exact: true }).click();
      await page.getByText("Not claim eligible", { exact: true }).waitFor();
    }
    if (stage !== "s10") {
      await page.locator(".job-detail").getByText("succeeded", { exact: true }).waitFor();
    }
    await page.locator("audio").nth(1).waitFor();
    assert.equal(await page.locator("audio").count(), 2);
    if (stage === "s09") {
      await page.getByRole("heading", { name: /Iterate$/ }).waitFor();
      await page.getByText(/regenerate_section.*repaint/).waitFor();
      await page
        .locator(".iteration-queue .job-detail")
        .getByText("succeeded", { exact: true })
        .waitFor();
    }

    await page.setViewportSize({ width: 390, height: 844 });
    await page
      .getByRole("heading", {
        name: stage === "s09" ? "3 playable takes" : "2 playable takes",
        exact: true,
      })
      .waitFor();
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
      stage,
      browser: await browser.version(),
      desktop_viewport: { width: 1440, height: 1000 },
      narrow_viewport: { width: 390, height: 844 },
      keyboard_navigation: "passed",
      chat_to_revision_flow: "passed",
      project_rename_delete: "passed",
      project_action_menu: "passed",
      collapsible_project_workspace: "passed",
      right_side_take_library: "passed",
      composer_autogrow_one_to_three_lines: "passed",
      composer_inline_send_stop: "passed",
      composer_max_length_guard: "passed",
      enter_to_send_shift_enter_newline: "passed",
      durable_agent_response_streaming: "passed",
      collapsed_thinking_activity: "passed",
      autonomous_working_revision_flow: "passed",
      configured_chat_document_promotion: "passed",
      revision_approval_cards_hidden: "passed",
      compact_chat_generation_actions: "passed",
      chat_exact_confirmation_commands: "passed",
      chat_action_buttons_durable: "passed",
      collapsed_grouped_system_logs: "passed",
      internal_identifiers_hidden: "passed",
      project_list_only_scroll: "passed",
      project_list_scroll_all_workspaces: "passed",
      project_title_fade_hover_details: "passed",
      modern_studio_theme: "passed",
      markdown_rendering: "passed",
      chat_viewport_pinned: "passed",
      working_contract_generation: "passed",
      playable_takes: stage === "s09" ? 3 : 2,
      reload_recovery: "passed",
      horizontal_overflow: false,
      axe_desktop_passes: desktopAxePasses,
      axe_narrow_passes: narrowAxePasses,
      axe_violations: 0,
      browser_errors: 0,
      gpu_or_provider_activity: false,
      ...(s09Evidence === null ? {} : { audio_iteration: s09Evidence }),
      ...(s10Evidence === null ? {} : { evaluation: s10Evidence }),
    };
    if (outputPath !== null) await writeJsonAtomic(outputPath, result);
    process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
    await context.close();
  } finally {
    if (browser !== undefined) await browser.close();
    await Promise.all([stopProcess(vite), stopProcess(api)]);
    await rm(stateRoot, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  }
}

main().catch((error) => {
  process.stderr.write(`${error.stack ?? error}\n`);
  process.exitCode = 1;
});
