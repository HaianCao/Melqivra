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
const extendFullLength = process.env.EXTEND_FULL_LENGTH === "true";
const resumeExtensionTurnCounts = (process.env.RESUME_EXTENSION_TURN_COUNTS ?? "")
  .split(",")
  .map((value) => Number(value.trim() || 0));
const finalStressSongIndex = Number(process.env.FINAL_STRESS_SONG_INDEX ?? -1);
const planResyncSongIndex = Number(process.env.PLAN_RESYNC_SONG_INDEX ?? -1);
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

async function inspectFullLengthContract(projectId) {
  const brief = await authorizedJson(
    `/v1/projects/${encodeURIComponent(projectId)}/documents/brief`,
  );
  const blueprint = await authorizedJson(
    `/v1/projects/${encodeURIComponent(projectId)}/documents/blueprint`,
  );
  const lyrics = await authorizedJson(
    `/v1/projects/${encodeURIComponent(projectId)}/documents/lyrics`,
  );
  const plan = await authorizedJson(
    `/v1/projects/${encodeURIComponent(projectId)}/documents/generation_plan`,
  );
  const briefPayload = brief.working?.payload;
  const blueprintPayload = blueprint.working?.payload;
  const lyricsPayload = lyrics.working?.payload;
  const planPayload = plan.working?.payload;
  assert.equal(briefPayload?.duration_seconds, 180);
  assert.equal(
    blueprintPayload?.sections?.reduce(
      (total, section) => total + Number(section.duration_seconds),
      0,
    ),
    180,
  );
  assert.equal(planPayload?.settings?.duration_seconds, 180);
  assert((lyricsPayload?.lines?.length ?? 0) >= 20, "full song lyrics are unexpectedly short");
  return {
    target_duration_seconds: 180,
    blueprint_section_count: blueprintPayload.sections.length,
    lyric_line_count: lyricsPayload.lines.length,
    generation_take_count: planPayload.take_count,
    contract_sha256: sha256(
      JSON.stringify({
        brief: briefPayload,
        blueprint: blueprintPayload,
        lyrics: lyricsPayload,
        plan: planPayload,
      }),
    ),
  };
}

const stamp = Date.now();
const songs = [
  {
    id: "after_rain",
    title: `Nắng Lên Sau Mưa ${stamp}`,
    concept: "electropop sôi động 122 BPM, giọng nữ, kể về hai người làm hòa sau một trận cãi vã; hook phải chứa câu 'nắng lên sau mưa'",
    revision: "Giữ nguyên Verse, rút Chorus còn bốn dòng rất dễ hát, thêm một hình ảnh hai người chạy xe qua phố lúc trời vừa tạnh.",
    fullRevision: "Ở Verse 2, thêm một khoảnh khắc cả hai im lặng rồi cùng bật cười; giữ Chorus ngắn và không lặp hook quá hai lần trong mỗi Chorus.",
  },
  {
    id: "bridge_lights",
    title: `Hai Đứa Trên Cầu ${stamp}`,
    concept: "pop-rock pha dance 128 BPM, song ca nam nữ, hai người hẹn nhau trên cây cầu đầy đèn sau giờ làm; hook đối đáp ngắn",
    revision: "Giữ cấu trúc, làm lời đối đáp tự nhiên hơn, tránh vần gượng và để hai giọng cùng hát câu cuối của Chorus.",
    fullRevision: "Cho Verse 2 đổi góc nhìn qua lại rõ hơn giữa hai người, còn Bridge phải là đoạn cả hai cùng hát thay vì thêm một lời hứa quá lớn.",
  },
  {
    id: "two_am_message",
    title: `Tin Nhắn Lúc Hai Giờ ${stamp}`,
    concept: "synthwave pop 118 BPM, giọng nam, một tin nhắn lúc hai giờ sáng khiến tình yêu cũ bắt đầu lại; vui, tinh nghịch, không bi lụy",
    revision: "Giữ hook chính nhưng thay mọi câu giải thích trực tiếp bằng chi tiết màn hình điện thoại, ban công và tiếng xe đêm.",
    fullRevision: "Thêm Pre-chorus thứ hai với chi tiết dấu ba chấm đang hiện trên màn hình, và làm Final Chorus sáng hơn nhưng vẫn tinh nghịch.",
  },
  {
    id: "summer_touch",
    title: `Chạm Nhẹ Mùa Hè ${stamp}`,
    concept: "funk-pop 124 BPM, song ca, tình yêu mới bắt đầu trong chuyến đi biển; bass rõ, guitar sạch, Chorus có nhịp vỗ tay",
    revision: "Làm Pre-chorus tăng năng lượng rõ hơn và sửa Chorus để từ khóa 'chạm nhẹ mùa hè' xuất hiện đúng một lần nhưng thật đáng nhớ.",
    fullRevision: "Verse 2 cần có một chi tiết rất đời thường ở quán ven biển; Bridge giảm bớt hình ảnh trừu tượng để hai giọng dễ đối đáp khi biểu diễn.",
  },
  {
    id: "hold_on",
    title: `Đừng Buông Tay ${stamp}`,
    concept: "dance-pop 126 BPM, giọng nữ dẫn và bè nam, hai người chọn ở lại cùng nhau giữa thành phố mất điện; cao trào sáng và ấm",
    revision: "Giữ Verse 1 nguyên văn, làm Bridge ít kịch tính hơn và để Final Chorus đổi một hình ảnh thay vì lặp lại hoàn toàn.",
    fullRevision: "Giữ nguyên Verse 1 như bản 30 giây, mở rộng Verse 2 bằng ánh đèn điện thoại và tiếng hàng xóm, còn Bridge phải ấm áp chứ không bi kịch.",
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

    if (extendFullLength) {
      const completedExtensionTurnCount = Math.min(
        5,
        Math.max(0, resumeExtensionTurnCounts[songIndex] ?? 0),
      );
      const extensionTurnIds = [
        "full_review",
        "full_structure",
        "full_lyrics",
        "full_lyrics_revision",
        "full_plan",
      ];
      turns.push(
        ...extensionTurnIds
          .slice(0, completedExtensionTurnCount)
          .map((id) => ({ id, recovered_from_existing_chat: true })),
      );
      if (completedExtensionTurnCount < 1) {
        turns.push(
          await sendTurn(page, song.id, {
            id: "full_review",
            prompt: "Hãy đọc bốn tài liệu hiện tại như một nhà sản xuất đang tiếp nhận demo 30 giây. Chỉ đánh giá cụ thể những gì cần mở rộng để thành ca khúc hoàn chỉnh đúng 180 giây, gồm cấu trúc, mật độ lời, cao trào và khoảng thở. Chưa sửa tài liệu nào, chưa tạo audio và chưa gửi GPU job. Trả lời bằng một bảng Ưu điểm / Rủi ro khi kéo dài / Cách xử lý.",
          }),
        );
      }
      if (completedExtensionTurnCount < 2) {
        turns.push(
          await sendTurn(page, song.id, {
            id: "full_structure",
            prompt: "Bây giờ hãy mở rộng và lưu Brief cùng Blueprint hiện tại thành một ca khúc hoàn chỉnh đúng 180 giây, vẫn giữ nguyên concept, ngôn ngữ, tempo và hướng vocal. Nếu Brief đã là 180 giây thì không tạo thêm một Brief revision trùng lặp. Khi sửa Blueprint, phải đọc bản hiện tại, giữ nguyên top-level document id, cung cấp đủ mọi field chuẩn của từng section, dùng ID duy nhất và đặt is_climax=true đúng một lần ở Final Chorus. Blueprint phải dùng chính xác: Intro 8 giây, Verse 1 24, Pre-chorus 1 12, Chorus 1 24, Verse 2 24, Pre-chorus 2 12, Chorus 2 24, Bridge 20, Final Chorus 24, Outro 8; tổng đúng 180 giây. Chỉ sửa Brief và Blueprint, chưa sửa Lyrics, chưa compile Generation Plan, chưa tạo audio. Cuối câu trả lời trình bày bảng Phần / Giây / Năng lượng / Vai trò.",
          }),
        );
      }
      if (completedExtensionTurnCount < 3) {
        turns.push(
          await sendTurn(page, song.id, {
            id: "full_lyrics",
            prompt: "Dựa trên Brief và Blueprint 180 giây vừa lưu, hãy mở rộng và lưu Lyrics tiếng Việt thành lời ca hoàn chỉnh cho mọi section có vocal. Giữ hook và những chỉnh sửa tốt từ bản 30 giây, thêm Verse 2, Pre-chorus 2, Bridge và Final Chorus; câu phải tự nhiên, dễ hát, có hình ảnh cụ thể, không nhồi quá nhiều chữ và không mô phỏng nghệ sĩ. Không đổi Brief hoặc Blueprint, chưa compile Generation Plan và không chạy audio. Cuối câu trả lời liệt kê số dòng theo từng section.",
          }),
        );
      }
      if (completedExtensionTurnCount < 4) {
        turns.push(
          await sendTurn(page, song.id, {
            id: "full_lyrics_revision",
            prompt: `Tôi đang duyệt bản full song như một khách hàng thật. Hãy đọc Lyrics 180 giây hiện tại, nêu ngắn gọn hai điểm còn máy móc hoặc khó hát rồi sửa trực tiếp theo yêu cầu này: ${song.fullRevision} Không đổi concept, tempo, Blueprint hay tổng thời lượng; chưa tạo audio. Cuối câu trả lời cho tôi bảng Section / Trước / Sau / Lý do.`,
          }),
        );
      }
      if (completedExtensionTurnCount < 5) {
        turns.push(
          await sendTurn(page, song.id, {
            id: "full_plan",
            prompt: "Kiểm tra chéo Brief, Blueprint và Lyrics full song hiện tại, sửa mâu thuẫn nhỏ nếu thật sự cần, rồi compile và lưu Generation Plan cho hai take vocal tiếng Việt dài đúng 180 giây. Take A trung thành với bản phối; Take B chỉ tăng độ mở và bè ở Final Chorus. Chưa gửi GPU job. Hãy nói rõ HeartMuLa và ACE trong dự án này là đường thử nghiệm, không phải backend tiếng Việt đã được xác minh, và tuyệt đối không tự động fallback.",
          }),
        );
      }
    }

    if (songIndex === finalStressSongIndex) {
      turns.push(
        await sendTurn(page, song.id, {
          id: "final_stress",
          prompt: "Đây là lượt duyệt cuối trước khi render. Hãy đọc Lyrics full song hiện tại, chỉ sửa các dòng chưa khóa trong Bridge để bớt chung chung và dùng một hình ảnh cụ thể phù hợp concept; giữ nguyên mọi section ID, hook, tempo, cấu trúc và tổng 180 giây. Sau khi lưu Lyrics, hãy compile và lưu lại Generation Plan hai take để nó trỏ đúng revision hiện tại. Không sửa Brief hoặc Blueprint, không tạo audio và không gửi GPU job. Cuối câu trả lời cho tôi bảng Bridge trước/sau và xác nhận Plan đã được đồng bộ.",
        }),
      );
    }
    if (songIndex === planResyncSongIndex) {
      turns.push(
        await sendTurn(page, song.id, {
          id: "plan_resync",
          prompt: "Lyrics full song vừa được khôi phục từ immutable history sau một narrow-edit lỗi. Hãy chỉ đọc Brief, Blueprint và Lyrics hiện tại, rồi compile và lưu lại Generation Plan hai take dài đúng 180 giây để plan trỏ tới Lyrics revision hiện tại. Không sửa bất kỳ tài liệu sáng tạo nào khác, không tạo audio và không gửi GPU job. Hãy xác nhận ngắn gọn rằng contract đã đồng bộ.",
        }),
      );
    }

    const documents = await inspectDocuments(page);
    const fullLengthContract = extendFullLength
      ? await inspectFullLengthContract(projectId)
      : null;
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
      full_length_contract: fullLengthContract,
    });
    await writeJsonAtomic({ status: "in_progress", songs: results, browser_errors: browserErrors });
  }

  assert.deepEqual(browserErrors, []);
  await writeJsonAtomic({
    status: extendFullLength ? "full_length_planned" : "planned",
    songs: results,
    browser_errors: browserErrors,
    gpu_activity: false,
  });
  await context.close();
} finally {
  await browser.close();
}

