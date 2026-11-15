import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { existsSync } from "node:fs";
import { writeFile } from "node:fs/promises";

import { chromium } from "playwright-core";

if (process.env.MELQIVRA_REAL_CHAT_APPROVED !== "true") {
  throw new Error("Set MELQIVRA_REAL_CHAT_APPROVED=true after explicit planner-use approval");
}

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

async function createProject(page, title) {
  const input = page.getByLabel("New project title");
  await input.fill(title);
  await input.press("Enter");
  await page
    .getByRole("button", { name: `Project actions for ${title}`, exact: true })
    .waitFor();
}

async function sendTurn(page, turn) {
  const composer = page.getByLabel("Message the studio agent");
  const finalMessages = page.locator(".chat-message.text");
  const beforeFinals = await finalMessages.count();
  const beforeCards = {
    thinking: await page.locator("details.thinking-panel").count(),
    system_log: await page.locator("details.system-log").count(),
    revision_approval: await page.locator(".chat-action-card.approval").count(),
  };
  const streamedStates = new Set();
  const startedAt = Date.now();
  await composer.fill(turn.prompt);
  await composer.press("Enter");

  const deadline = startedAt + 300_000;
  while (Date.now() < deadline && (await finalMessages.count()) === beforeFinals) {
    const streaming = page.getByLabel("Melqivra streaming message");
    if ((await streaming.count()) > 0) {
      const text = await streaming.last().textContent();
      if (text !== null) streamedStates.add(text);
    }
    await new Promise((resolve) => setTimeout(resolve, 60));
  }
  assert.equal(await finalMessages.count(), beforeFinals + 1, `${turn.id} produced no final reply`);
  const finalMessage = finalMessages.nth(beforeFinals);
  await finalMessage.waitFor();
  const text = (await finalMessage.locator(".chat-markdown").textContent()) ?? "";
  await page.getByRole("button", { name: "Send message", exact: true }).waitFor({ timeout: 10_000 });
  assert.doesNotMatch(
    text,
    /\b(?:rev|prj|approval|job|turn|call|cnv|artifact|take)[_-][a-z0-9_-]+\b/i,
    `${turn.id} exposed an internal server identifier`,
  );
  const afterCards = {
    thinking: await page.locator("details.thinking-panel").count(),
    system_log: await page.locator("details.system-log").count(),
    revision_approval: await page.locator(".chat-action-card.approval").count(),
  };
  const newThinkingPanels = afterCards.thinking - beforeCards.thinking;
  assert.equal(newThinkingPanels, 1, `${turn.id} did not render one Thinking disclosure`);
  const thinkingPanel = page.locator("details.thinking-panel").nth(beforeCards.thinking);
  assert.equal(await thinkingPanel.evaluate((element) => element.open), false);
  assert.equal(
    await thinkingPanel.locator("details.system-log").count(),
    afterCards.system_log - beforeCards.system_log,
    `${turn.id} left tool activity outside its Thinking disclosure`,
  );
  const result = {
    id: turn.id,
    language: turn.language,
    latency_ms: Date.now() - startedAt,
    streamed_state_count: streamedStates.size,
    response_sha256: sha256(text),
    response_characters: text.length,
    markdown_tables: await finalMessage.locator("table").count(),
    markdown_headings: await finalMessage.locator("h1, h2, h3, h4").count(),
    markdown_lists: await finalMessage.locator("ul, ol").count(),
    cards: Object.fromEntries(
      Object.entries(afterCards).map(([key, value]) => [key, value - beforeCards[key]]),
    ),
  };
  process.stdout.write(`${JSON.stringify(result)}\n`);
  return result;
}

const webUrl = process.env.REAL_CHAT_WEB_URL ?? "http://127.0.0.1:4182";
const outputPath = process.argv.find((argument) => argument.startsWith("--output="))?.slice(9);
const maxTurnsArgument = process.argv
  .find((argument) => argument.startsWith("--max-turns="))
  ?.slice(12);
const maxTurns = maxTurnsArgument === undefined ? Number.MAX_SAFE_INTEGER : Number(maxTurnsArgument);
if (!Number.isInteger(maxTurns) || maxTurns <= 0) {
  throw new Error("--max-turns must be a positive integer");
}
const stamp = Date.now();
const sessions = [
  {
    language: "vi",
    title: `QA Vietnamese song ${stamp}`,
    turns: [
      {
        id: "vi_brief",
        language: "vi",
        prompt: "Hãy cùng tôi xây dựng từng bước một ca khúc tiếng Việt hoàn chỉnh. Trong lượt này chỉ tạo hoặc cập nhật Brief, chưa tạo blueprint, lời hay audio. Bài hát kể về một người trở lại Sài Gòn sau nhiều năm, phong cách indie pop pha city pop, giọng nữ, 104 BPM, khoảng 3 phút 20 giây, cảm xúc hoài niệm nhưng kết thúc hy vọng. Không mô phỏng nghệ sĩ cụ thể. Hãy nói rõ điều bạn đã lưu vào project.",
      },
      {
        id: "vi_blueprint_table",
        language: "vi",
        prompt: "Dựa trên Brief đang có, chỉ tạo hoặc cập nhật Blueprint với intro, verse 1, pre-chorus, chorus, verse 2, bridge, final chorus và outro; tổng thời lượng phải khớp Brief. Chưa viết lời và không tạo audio. Trong câu trả lời cuối, hãy trình bày cấu trúc bằng một bảng Markdown có các cột Phần, Thời lượng, Năng lượng, Vai trò.",
      },
      {
        id: "vi_lyrics",
        language: "vi",
        prompt: "Bây giờ hãy viết Lyrics tiếng Việt theo Blueprint hiện tại. Giữ ngôn ngữ tự nhiên miền Nam nhưng dễ hiểu toàn quốc, không dùng lời sáo rỗng; chorus phải có hook ngắn chứa hình ảnh 'đèn vàng qua mưa', bridge đổi góc nhìn sang hiện tại. Chỉ cập nhật Lyrics, chưa compile generation plan và không tạo audio. Cuối câu trả lời hãy liệt kê các section đã viết.",
      },
      {
        id: "vi_revision",
        language: "vi",
        prompt: "Hãy tinh chỉnh Lyrics hiện tại: giữ nguyên toàn bộ Verse 1, viết lại Chorus ngắn gọn và dễ hát hơn, mỗi dòng chorus không quá 9 âm tiết nếu hợp lý, đồng thời làm Bridge bớt giải thích trực tiếp. Chỉ sửa đúng các phần cần thiết, không tạo audio. Hãy tóm tắt diff bằng bảng Markdown gồm Phần, Thay đổi, Lý do.",
      },
      {
        id: "vi_plan",
        language: "vi",
        prompt: "Kiểm tra Brief, Blueprint và Lyrics hiện tại rồi compile Generation Plan cho 2 take khác nhau nhưng chưa xin approval và tuyệt đối không chạy generation. Một take trung thành, một take sáng hơn ở final chorus. Câu trả lời cuối cần có bảng Markdown so sánh Take, Seed/biến thể, Mục tiêu và xác nhận rõ không có GPU job nào được gửi.",
      },
    ],
  },
  {
    language: "en",
    title: `QA English song ${stamp}`,
    turns: [
      {
        id: "en_brief",
        language: "en",
        prompt: "Let us build an English song step by step. In this turn, only create or update the Brief; do not create a blueprint, lyrics, generation plan, approval, or audio. The song is an alternative folk duet about two siblings packing their childhood home, 78 BPM, around 3 minutes 40 seconds, intimate verses and a cathartic but restrained ending. Do not imitate a named artist. Summarize what was saved to the project.",
      },
      {
        id: "en_blueprint_table",
        language: "en",
        prompt: "Using the current Brief, create only the Blueprint with intro, verse 1, verse 2, shared refrain, instrumental interlude, bridge, final refrain, and outro. Make section durations add up to the Brief. Do not write lyrics or generate audio. End with a Markdown table containing Section, Seconds, Energy, and Narrative job.",
      },
      {
        id: "en_lyrics",
        language: "en",
        prompt: "Write the English Lyrics from the current Blueprint. Give each sibling a distinct perspective, use concrete household objects instead of abstract exposition, and make the shared refrain memorable without forced rhyme. Only update Lyrics; no generation plan or audio. End with a concise section checklist.",
      },
      {
        id: "en_revision",
        language: "en",
        prompt: "Revise the current Lyrics narrowly: preserve Verse 1 exactly, reduce Verse 2 by about two lines, make the bridge less sentimental, and strengthen the final refrain with one changed image rather than simply repeating it. Do not touch other project documents or generate audio. Summarize the diff in a Markdown table with Section, Change, and Reason.",
      },
      {
        id: "en_plan",
        language: "en",
        prompt: "Review the current Brief, Blueprint, and Lyrics, then compile a two-take Generation Plan without requesting approval and without submitting any GPU or audio job. Take A should prioritize intimacy; Take B should widen the final refrain while preserving the arrangement. Finish with a Markdown comparison table and explicitly state that no generation was submitted.",
      },
    ],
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
  let remainingTurns = maxTurns;
  for (const session of sessions) {
    if (remainingTurns === 0) break;
    await createProject(page, session.title);
    for (const turn of session.turns) {
      if (remainingTurns === 0) break;
      results.push(await sendTurn(page, turn));
      remainingTurns -= 1;
    }
  }
  assert.equal(
    results.every((result) => result.cards.revision_approval === 0),
    true,
    "real planner conversation exposed revision approval cards",
  );
  assert.equal(
    results.every((result) => result.cards.thinking === 1),
    true,
    "real planner conversation did not render one Thinking disclosure per turn",
  );
  assert.deepEqual(browserErrors, [], `browser errors: ${JSON.stringify(browserErrors)}`);
  const summary = {
    status: "passed",
    turns: results,
    browser_errors: browserErrors,
    provider_activity: "planner_only",
    gpu_or_audio_generation_activity: false,
  };
  if (outputPath !== undefined) await writeFile(outputPath, `${JSON.stringify(summary, null, 2)}\n`);
  process.stdout.write(`${JSON.stringify({ status: summary.status, turn_count: results.length })}\n`);
  await context.close();
} finally {
  await browser.close();
}
