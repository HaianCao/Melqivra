import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { existsSync } from "node:fs";
import { mkdir, rename, rm, writeFile } from "node:fs/promises";
import path from "node:path";

import { chromium } from "playwright-core";

if (process.env.MELQIVRA_FIVE_SONG_APPROVED !== "true") {
  throw new Error("Set MELQIVRA_FIVE_SONG_APPROVED=true after explicit planner-use approval");
}

const webUrl = process.env.REAL_CHAT_WEB_URL ?? "http://127.0.0.1:4178";
const apiUrl = process.env.REAL_CHAT_API_URL ?? "http://127.0.0.1:8018";
const resumeProjectIds = (process.env.RESUME_PROJECT_IDS ?? "")
  .split(",")
  .map((value) => value.trim())
  .filter(Boolean);
const resumeTurnCounts = (process.env.RESUME_TURN_COUNTS ?? "")
  .split(",")
  .map((value) => Number(value.trim() || 0));
const startSongIndex = Math.max(0, Number(process.env.START_SONG_INDEX ?? 0));
const outputPath = path.resolve(
  process.cwd(),
  process.argv.find((argument) => argument.startsWith("--output="))?.slice(9)
    ?? "../data/five-song-chat-results.json",
);

function chromeExecutable() {
  const candidates = [
    process.env.S08_CHROME_PATH,
    "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
    "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
  ].filter(Boolean);
  const selected = candidates.find((candidate) => existsSync(candidate));
  if (selected === undefined) throw new Error("Chrome is unavailable");
  return selected;
}

function sha256(value) {
  return createHash("sha256").update(value, "utf8").digest("hex");
}

async function writeJsonAtomic(payload) {
  await mkdir(path.dirname(outputPath), { recursive: true });
  const temporary = `${outputPath}.${process.pid}.tmp`;
  try {
    await writeFile(temporary, `${JSON.stringify(payload, null, 2)}\n`, "utf8");
    await rename(temporary, outputPath);
  } finally {
    await rm(temporary, { force: true });
  }
}

async function authorizedJson(pathName) {
  const response = await fetch(`${apiUrl}${pathName}`, {
    headers: { "X-User-Id": "usr_local" },
  });
  if (!response.ok) {
    throw new Error(`${pathName} returned HTTP ${response.status}: ${await response.text()}`);
  }
  return response.json();
}

async function createProject(page, title) {
  const input = page.getByLabel("New project title");
  await input.fill(title);
  await input.press("Enter");
  await page
    .getByRole("button", { name: `Project actions for ${title}`, exact: true })
    .waitFor();
  const projectId = new URL(page.url()).searchParams.get("project");
  assert.notEqual(projectId, null, `${title} did not become the active project`);
  return projectId;
}

async function sendTurn(page, songId, turn) {
  const composer = page.getByLabel("Message the studio agent");
  const finalMessages = page.locator(".chat-message.text");
  const initialFinals = await finalMessages.count();
  const beforeThinking = await page.locator("details.thinking-panel").count();
  const streamedStates = new Set();
  const startedAt = Date.now();
  let message = null;
  let text = "";
  let attempts = 0;
  let reloadRecoveries = 0;

  for (attempts = 1; attempts <= 3; attempts += 1) {
    const beforeAttemptFinals = await finalMessages.count();
    const beforeAttemptThinking = await page.locator("details.thinking-panel").count();
    try {
      await page
        .getByRole("button", { name: "Send message", exact: true })
        .waitFor({ timeout: 10_000 });
    } catch {
      await page.reload({ waitUntil: "networkidle" });
      await page.getByText("Service connected", { exact: true }).waitFor();
      await page.getByRole("button", { name: "Send message", exact: true }).waitFor();
      reloadRecoveries += 1;
    }
    await composer.fill(turn.prompt);
    await composer.press("Enter");

    const deadline = Date.now() + 300_000;
    while (Date.now() < deadline && (await finalMessages.count()) === beforeAttemptFinals) {
      const streaming = page.getByLabel("Melqivra streaming message");
      if ((await streaming.count()) > 0) {
        const partial = await streaming.last().textContent();
        if (partial !== null) streamedStates.add(partial);
      }
      const sendButton = page.getByRole("button", { name: "Send message", exact: true });
      const thinkingFinished =
        (await page.locator("details.thinking-panel").count()) > beforeAttemptThinking
        && (await sendButton.count()) > 0
        && await sendButton.isVisible();
      if (thinkingFinished) break;
      await new Promise((resolve) => setTimeout(resolve, 80));
    }

    if ((await finalMessages.count()) === beforeAttemptFinals) {
      if (attempts < 3) continue;
      throw new Error(`${songId}/${turn.id} produced no final reply after ${attempts} attempts`);
    }
    message = finalMessages.nth(beforeAttemptFinals);
    text = (await message.locator(".chat-markdown").textContent()) ?? "";
    if (/gửi lại yêu cầu|send this request again/i.test(text)) {
      if (attempts < 3) continue;
      throw new Error(`${songId}/${turn.id} exhausted planner retries`);
    }
    break;
  }

  assert.notEqual(message, null, `${songId}/${turn.id} produced no final reply`);
  assert((await finalMessages.count()) > initialFinals);
  assert.doesNotMatch(text, /Agent time limit exceeded/i);
  assert.doesNotMatch(
    text,
    /\b(?:rev|prj|approval|job|turn|call|cnv|artifact|take)[_-][a-z0-9][a-z0-9_-]{7,}\b/i,
  );
  assert.equal(await page.locator("details.thinking-panel").count(), beforeThinking + attempts);
  await page.getByRole("button", { name: "Send message", exact: true }).waitFor();

  const result = {
    id: turn.id,
    attempts,
    reload_recoveries: reloadRecoveries,
    latency_ms: Date.now() - startedAt,
    streamed_state_count: streamedStates.size,
    response_sha256: sha256(text),
    response_characters: text.length,
    markdown_tables: await message.locator("table").count(),
  };
  process.stdout.write(`${JSON.stringify({ song: songId, ...result })}\n`);
  return result;
}

async function inspectDocuments(page) {
  await page.getByRole("button", { name: "Documents", exact: true }).click();
  await page.locator(".document-workspace").waitFor();
  const documents = {};
  for (const name of ["Brief", "Blueprint", "Lyrics", "Generation plan"]) {
    let workspace;
    let loaded = false;
    for (let attempt = 1; attempt <= 3; attempt += 1) {
      await page.getByRole("button", { name, exact: true }).click();
      workspace = page.locator(".document-workspace");
      await workspace.getByRole("heading", { name: new RegExp(` · ${name}$`) }).waitFor();
      try {
        await workspace.getByText("Saved safely", { exact: true }).waitFor({ timeout: 20_000 });
        await workspace
          .getByText("Current version selected", { exact: true })
          .waitFor({ timeout: 20_000 });
        loaded = true;
        break;
      } catch (error) {
        if (attempt === 3) throw error;
        await page.reload({ waitUntil: "networkidle" });
        await page.getByText("Service connected", { exact: true }).waitFor();
        await page.getByRole("button", { name: "Documents", exact: true }).click();
        await page.locator(".document-workspace").waitFor();
      }
    }
    assert.equal(loaded, true, `${name} did not load its saved current revision`);
    const text = (await workspace.innerText()) ?? "";
    assert.doesNotMatch(
      text,
      /\b(?:rev|prj|req|approval|job|turn|call|cnv|artifact|take|doc|sec)[_-][a-z0-9][a-z0-9_-]{7,}\b/i,
    );
    documents[name] = {
      visible_characters: text.length,
      content_sha256: sha256(text),
    };
  }
  await page.getByRole("button", { name: "Conversation", exact: true }).click();
  await page.getByLabel("Message the studio agent").waitFor();
  return documents;
}

const stamp = Date.now();
const songs = [
  {
    id: "after_rain",
    title: `Nắng Lên Sau Mưa ${stamp}`,
    concept: "electropop sôi động 122 BPM, giọng nữ, kể về hai người làm hòa sau một trận cãi vã; hook phải chứa câu 'nắng lên sau mưa'",
    revision: "Giữ nguyên Verse, rút Chorus còn bốn dòng rất dễ hát, thêm một hình ảnh hai người chạy xe qua phố lúc trời vừa tạnh.",
  },
  {
    id: "bridge_lights",
    title: `Hai Đứa Trên Cầu ${stamp}`,
    concept: "pop-rock pha dance 128 BPM, song ca nam nữ, hai người hẹn nhau trên cây cầu đầy đèn sau giờ làm; hook đối đáp ngắn",
    revision: "Giữ cấu trúc, làm lời đối đáp tự nhiên hơn, tránh vần gượng và để hai giọng cùng hát câu cuối của Chorus.",
  },
  {
    id: "two_am_message",
    title: `Tin Nhắn Lúc Hai Giờ ${stamp}`,
    concept: "synthwave pop 118 BPM, giọng nam, một tin nhắn lúc hai giờ sáng khiến tình yêu cũ bắt đầu lại; vui, tinh nghịch, không bi lụy",
    revision: "Giữ hook chính nhưng thay mọi câu giải thích trực tiếp bằng chi tiết màn hình điện thoại, ban công và tiếng xe đêm.",
  },
  {
    id: "summer_touch",
    title: `Chạm Nhẹ Mùa Hè ${stamp}`,
    concept: "funk-pop 124 BPM, song ca, tình yêu mới bắt đầu trong chuyến đi biển; bass rõ, guitar sạch, Chorus có nhịp vỗ tay",
    revision: "Làm Pre-chorus tăng năng lượng rõ hơn và sửa Chorus để từ khóa 'chạm nhẹ mùa hè' xuất hiện đúng một lần nhưng thật đáng nhớ.",
  },
  {
    id: "hold_on",
    title: `Đừng Buông Tay ${stamp}`,
    concept: "dance-pop 126 BPM, giọng nữ dẫn và bè nam, hai người chọn ở lại cùng nhau giữa thành phố mất điện; cao trào sáng và ấm",
    revision: "Giữ Verse 1 nguyên văn, làm Bridge ít kịch tính hơn và để Final Chorus đổi một hình ảnh thay vì lặp lại hoàn toàn.",
  },
];

const browserErrors = [];
const results = [];
const browser = await chromium.launch({ executablePath: chromeExecutable(), headless: true });
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const page = await context.newPage();
  page.on("pageerror", (error) => browserErrors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") browserErrors.push(message.text());
  });
  await page.goto(webUrl, { waitUntil: "networkidle" });
  await page.getByText("Service connected", { exact: true }).waitFor();

  for (const [songIndex, song] of songs.entries()) {
    if (songIndex < startSongIndex) continue;
    const existingProjectId = resumeProjectIds[songIndex] ?? null;
    const completedTurnCount = Math.min(5, Math.max(0, resumeTurnCounts[songIndex] ?? 0));
    const projectId = existingProjectId !== null
      ? existingProjectId
      : await createProject(page, song.title);
    const knownTurnIds = ["brief", "blueprint", "lyrics", "revise", "plan"];
    const turns = knownTurnIds
      .slice(0, completedTurnCount)
      .map((id) => ({ id, recovered_from_existing_chat: true }));
    if (existingProjectId !== null) {
      await page.goto(
        `${webUrl}/?project=${encodeURIComponent(projectId)}&document=brief&view=chat`,
        { waitUntil: "networkidle" },
      );
      await page.getByLabel("Message the studio agent").waitFor();
    }
    if (completedTurnCount < 1) {
      turns.push(
        await sendTurn(page, song.id, {
          id: "brief",
          prompt: `Hãy làm việc như một nhà sản xuất âm nhạc cùng tôi. Trong lượt này chỉ tạo và lưu Brief cho một ca khúc tiếng Việt hoàn chỉnh dài đúng 30 giây: ${song.concept}. Lời và ý tưởng phải hoàn toàn nguyên bản, không mô phỏng nghệ sĩ cụ thể. Chưa tạo Blueprint, Lyrics, Generation Plan hay audio. Hãy tóm tắt Brief đã lưu.`,
        }),
      );
    }
    if (completedTurnCount < 2) {
      turns.push(
        await sendTurn(page, song.id, {
          id: "blueprint",
          prompt: "Đọc Brief hiện tại rồi chỉ tạo và lưu Blueprint 30 giây gồm Intro, Verse, Chorus và Outro. Phân bổ thời lượng phải cộng đúng 30 giây, năng lượng tăng rõ vào Chorus và phần chuyển phải hợp lý. Chưa viết Lyrics, chưa tạo Generation Plan và không chạy audio. Cuối câu trả lời trình bày bảng Phần / Giây / Năng lượng / Vai trò.",
        }),
      );
    }
    if (completedTurnCount < 3) {
      turns.push(
        await sendTurn(page, song.id, {
          id: "lyrics",
          prompt: "Dựa trên Brief và Blueprint hiện tại, chỉ viết và lưu Lyrics tiếng Việt hoàn chỉnh cho đúng cấu trúc 30 giây. Lời tự nhiên, dễ hát, giàu hình ảnh cụ thể, không sáo rỗng và không mô phỏng nghệ sĩ. Chưa tạo Generation Plan và không chạy audio. Cuối câu trả lời liệt kê các section đã lưu.",
        }),
      );
    }
    if (completedTurnCount < 4) {
      turns.push(
        await sendTurn(page, song.id, {
          id: "revise",
          prompt: `Hãy đọc lại Lyrics hiện tại như một khách hàng thật đang duyệt bài, nêu ngắn gọn một điểm chưa ổn rồi sửa trực tiếp: ${song.revision} Không đổi Brief, Blueprint hay thời lượng 30 giây; chưa tạo Generation Plan và không chạy audio. Cuối câu trả lời cho tôi bảng diff Phần / Thay đổi / Lý do.`,
        }),
      );
    }
    if (completedTurnCount < 5) {
      turns.push(
        await sendTurn(page, song.id, {
        id: "plan",
        prompt: "Kiểm tra lại Brief, Blueprint và Lyrics hiện tại, sửa mọi mâu thuẫn nhỏ nếu có, rồi compile và lưu Generation Plan cho hai take 30 giây khác nhau. Đây là ca khúc tiếng Việt có vocal; Take A trung thành với bản phối, Take B đẩy cao trào Chorus. Chưa gửi GPU job. Hãy nói rõ backend nào thực sự được hệ thống hỗ trợ và backend nào chỉ có thể thử nghiệm, không được tự động fallback.",
        }),
      );
    }

    const documents = await inspectDocuments(page);
    const project = await authorizedJson(`/v1/projects/${encodeURIComponent(projectId)}`);
    const generation = await authorizedJson(
      `/v1/projects/${encodeURIComponent(projectId)}/generation`,
    );
    const jobPage = await authorizedJson("/v1/gpu/jobs?limit=100");
    const projectJobs = jobPage.items.filter((job) => job.project_id === projectId);
    assert.equal(project.selections.length, 4);
    assert.equal(
      project.selections.every(
        (selection) => selection.working_revision_id === selection.accepted_revision_id,
      ),
      true,
    );
    assert.equal(projectJobs.length, 0);
    results.push({
      id: song.id,
      title: project.project.title,
      project_id: projectId,
      turns,
      documents,
      candidate_backends: generation.candidates.map((candidate) => candidate.backend_id),
      gpu_jobs_before_authorization: projectJobs.length,
    });
    await writeJsonAtomic({ status: "in_progress", songs: results, browser_errors: browserErrors });
  }

  assert.deepEqual(browserErrors, []);
  await writeJsonAtomic({
    status: "planned",
    songs: results,
    browser_errors: browserErrors,
    gpu_activity: false,
  });
  await context.close();
} finally {
  await browser.close();
}

