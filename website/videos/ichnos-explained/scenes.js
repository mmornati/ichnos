/* Ichnos, explained: scenes of a canvas video (see ../engine/engine.js).
 *
 * Each scene is fn(t, d, cues): t = local time in seconds, d = scene duration, cues = the spoken
 * sentences from timing.js. Animations hook onto at(cues, i), the start of sentence i.
 * Rule: a pure function of t. No Math.random(), no Date.now().
 *
 * The look is the landing page's survey plate: paper, sepia ink, one red for what has to run,
 * one slate for what stayed still. Every figure is in docs/findings.md.
 */
"use strict";

const SERIF = '"Cardo", "Iowan Old Style", Georgia, serif';

const STR = {
  en: {
    pTitle: "CI runs everything, every time.",
    pFile: ".github/workflows/ci.yml",
    pRepo: "what the tests really read",
    pMiss: "not in the filter",
    pLater: "six months later",
    rLead: "One rule instead of a list of paths",
    r1: "A command that passed",
    r2: "is not run again while",
    r3: "everything it read",
    r4: "is unchanged.",
    fTitle: "A footprint: what a command read",
    fCmd: "pytest tests/test_api.py",
    fFiles: "files", fFilesEx: "src/api.py", fFilesWhy: "it read",
    fList: "listings", fListEx: "tests/fixtures/", fListWhy: "it listed",
    fAbs: "absent", fAbsEx: "conftest.py", fAbsWhy: "it looked for, and did not find",
    fSame: "unchanged", fChanged: "changed", fRun: "runs again",
    wTitle: "Three ways to use it, safest first",
    w1: "Ask GitHub what the pull request passed", w1s: "nothing stored, read-only", w1p: "in service on four repositories",
    w2: "Remember that these exact files passed", w2s: "docker builds, browser tests", w2p: "works",
    w3: "Trace every command", w3s: "skip what a change cannot reach", w3p: "experimental",
    qTitle: "On a pull request: decided before the jobs start",
    qPull: "pull request", qFile: "docs/guide.md", qEdited: "edited",
    qPlan: "plan", qPlanS: "a few seconds, nothing installed",
    qJ1: "tests", qJ2: "lint", qJ3: "docs",
    qNot: "not started", qRuns: "runs",
    qWatch: "watched as a whole, by inode",
    qWatchS: "steps · other people's actions · containers",
    qReal: "a 16-minute job, 166 real pushes", qHand: "hand-written filter", qIch: "Ichnos",
    qHandV: "137 starts", qIchV: "110 starts",
    mTitle: "Measured, not promised",
    mSkips: "skipped tests, run again to check",
    mCond: "ai-running-coach · 12 merges · 29 November 2026",
    mWrong: "wrong", mZero: "0",
    mRun: "the run on main after a merge · graft",
    mBefore: "before", mAfter: "with Ichnos", mB: "6.0 min", mA: "17 s",
    lTitle: "What tracing costs",
    lCond: "1,140 test classes · three GitHub runners · 29 November 2026",
    lPlain: "no tracing", lE: "eBPF", lS: "strace",
    lPlainV: "1×", lEV: "1.3×", lSV: "1.8× to 2×",
    lCoupled: "short jobs, tightly coupled code: nothing saved",
    lStamp: "EXPERIMENTAL",
    sTitle: "Start with the safe one",
    s1: "a few lines in a workflow", s2: "nothing stored", s3: "no write access",
    sUrl: "github.com/mmornati/ichnos",
    sOpen: "open source · MIT",
  },
};

/* ---- drawing helpers -------------------------------------------------- */

/* A three-toed track, the mark of the project. Points up before rotation. */
function track(x, y, size, rot, color, alpha, lw) {
  if (alpha <= 0) return;
  ctx.save();
  ctx.globalAlpha *= alpha;
  ctx.translate(x, y);
  ctx.rotate(rot || 0);
  ctx.scale(size / 48, size / 48);
  ctx.strokeStyle = color;
  ctx.lineWidth = lw || 3.4;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.beginPath();
  ctx.moveTo(0, 20); ctx.lineTo(0, 2);
  ctx.moveTo(0, 4); ctx.lineTo(-11, -14);
  ctx.moveTo(0, 2); ctx.lineTo(0, -20);
  ctx.moveTo(0, 4); ctx.lineTo(11, -14);
  ctx.stroke();
  ctx.restore();
}

function title(s, k, y) {
  const e = outCubic(k);
  text(s, 80, (y || 118) + (1 - e) * 14, { size: 44, weight: 700, font: SERIF, color: C.ink, alpha: e });
}

function rule(x1, y, x2, color, k, lw) {
  if (k <= 0) return;
  line([[x1, y], [lerp(x1, x2, outCubic(k)), y]], color || C.line, lw || 1);
}

/* Paper: a flat sheet with a margin rule, no grid and no gradient. */
function paper() {
  ctx.fillStyle = C.bg;
  ctx.fillRect(0, 0, W, H);
  ctx.fillStyle = C.panel;
  ctx.fillRect(40, 34, W - 80, H - 84);
  ctx.strokeStyle = C.line;
  ctx.lineWidth = 1;
  ctx.strokeRect(40.5, 34.5, W - 81, H - 85);
}

function stamp(s, x, y, k, color, rot) {
  if (k <= 0) return;
  const e = outBack(k), w = measure(s, 20, 600, MONO) + 34;
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(rot || -0.06);
  ctx.scale(lerp(1.5, 1, e), lerp(1.5, 1, e));
  ctx.globalAlpha *= clamp(k * 2);
  ctx.strokeStyle = color;
  ctx.lineWidth = 2.5;
  ctx.strokeRect(-w / 2, -21, w, 42);
  text(s, 0, 7, { size: 20, weight: 600, font: MONO, color: color, align: "center", spacing: "1px" });
  ctx.restore();
}

/* ---- scenes ----------------------------------------------------------- */

function sProblem(t, d, cues) {
  const a1 = at(cues, 1, 5.7), a2 = at(cues, 2, 8);
  title(S.pTitle, seg(t, 0.2, 0.9));

  // Left: the hand-written filter.
  const px = 80, py = 180, pw = 520, ph = 380;
  panel(px, py, pw, ph, { r: 3, fill: C.term, stroke: false });
  text(S.pFile, px + 24, py + 36, { size: 15, font: MONO, color: "#a99c85" });
  const rows = ["on:", "  pull_request:", "    paths:", '      - "src/**"', '      - "tests/**"', '      - "pyproject.toml"'];
  rows.forEach((r, i) => {
    const a = i < 3 ? 0.5 + i * 0.15 : a1 + (i - 3) * 0.45;
    const k = seg(t, a, a + 0.5);
    text(typed(r, k), px + 24, py + 86 + i * 40, { size: 21, font: MONO, color: i < 3 ? C.termInk : "#a9cfc9", alpha: clamp(k * 3) });
  });

  // Right: what the tests really read, six months later.
  const fx = 700, fy = 196;
  text(S.pRepo, fx, fy, { size: 18, color: C.faint, alpha: seg(t, 1.2, 1.8) });
  rule(fx, fy + 14, 1200, C.ink, seg(t, 1.2, 2));
  const files = [["src/api.py", 0], ["tests/test_api.py", 0], ["pyproject.toml", 0], ["config/defaults.toml", 1], ["docs/examples/*.json", 1], ["schema/v2.sql", 1]];
  files.forEach(([name, late], i) => {
    const a = late ? a2 + (i - 3) * 0.3 : 1.6 + i * 0.25;
    const k = seg(t, a, a + 0.5);
    const y = fy + 58 + i * 52;
    track(fx + 14, y - 8, 30, 0.2, late ? C.accent : C.faint, k, 3.6);
    text(name, fx + 44, y, { size: 21, font: MONO, color: late ? C.warn : C.ink, alpha: k });
    if (late) text(S.pMiss, 1200, y, { size: 16, color: C.warn, align: "right", alpha: seg(t, a + 0.3, a + 0.8) });
    rule(fx, y + 18, 1200, C.line, k);
  });
  stamp(S.pLater.toUpperCase(), 340, 522, seg(t, a2, a2 + 0.5), C.accent, -0.05);
}

function sRule(t, d, cues) {
  const a1 = at(cues, 1, 3);
  text(S.rLead, 640, 150, { size: 22, color: C.faint, align: "center", alpha: seg(t, 0.3, 0.9) });
  const lines = [[S.r1, 0], [S.r2, 1.1], [S.r3, 2.5], [S.r4, 3.4]];
  lines.forEach(([s, off], i) => {
    const k = outCubic(seg(t, a1 + off, a1 + off + 0.6));
    const y = 262 + i * 84 + (1 - k) * 16;
    const hot = i === 2;
    text(s, 640, y, { size: 66, weight: hot ? 700 : 400, font: SERIF, color: hot ? C.warn : C.ink, align: "center", alpha: k });
    if (hot) {
      const w = measure(s, 66, 700, SERIF);
      rule(640 - w / 2, y + 16, 640 + w / 2, C.accent, seg(t, a1 + off + 0.4, a1 + off + 1.1), 4);
    }
  });
  track(640, 590 - 14 * outCubic(seg(t, 0.4, 1.2)), 44, 0, C.ink, seg(t, 0.4, 1.2), 3.6);
}

function sFootprint(t, d, cues) {
  const a1 = at(cues, 1, 2.7), a2 = at(cues, 2, 8.2);
  title(S.fTitle, seg(t, 0.2, 0.9));
  // The command.
  const cx = 80, cy = 200;
  panel(cx, cy, 420, 64, { r: 3, fill: C.term, stroke: false, alpha: seg(t, 0.4, 0.9) });
  text("$ " + typed(S.fCmd, seg(t, 0.5, 1.5)), cx + 22, cy + 40, { size: 21, font: MONO, color: C.termInk, alpha: seg(t, 0.4, 0.9) });

  // Three kinds of track, appearing as they are named.
  const rows = [
    [S.fFiles, S.fFilesEx, S.fFilesWhy, a1, [3.4, null]],
    [S.fList, S.fListEx, S.fListWhy, a1 + 1.9, [3.4, null]],
    [S.fAbs, S.fAbsEx, S.fAbsWhy, a1 + 3.3, [3.4, [3, 5]]],
  ];
  rows.forEach(([kind, ex, why, a, style], i) => {
    const k = seg(t, a, a + 0.6), y = 340 + i * 82;
    const changed = i === 0 ? seg(t, a2, a2 + 0.5) : 0;
    arrow(300, cy + 70, 300, 300, seg(t, a1 - 0.4, a1 + 0.2), C.faint);
    ctx.save();
    if (style[1]) ctx.setLineDash(style[1]);
    track(120, y - 8, 46, 0, changed > 0.5 ? C.accent : C.ink, k);
    ctx.restore();
    text(kind, 170, y, { size: 22, weight: 500, font: MONO, color: C.ink, alpha: k });
    text(ex, 330, y, { size: 22, font: MONO, color: changed > 0.5 ? C.warn : C.soft, alpha: k });
    text(why, 640, y, { size: 19, color: C.faint, alpha: seg(t, a + 0.2, a + 0.8) });
    rule(80, y + 24, 1200, C.line, k);
    // After the last sentence: what stayed still, and what did not.
    const m = seg(t, a2 + 0.2 + i * 0.15, a2 + 0.7 + i * 0.15);
    if (i === 0) text(S.fChanged, 1200, y, { size: 19, weight: 600, color: C.warn, align: "right", alpha: m });
    else { check(1088, y - 7, 9, C.good, m); text(S.fSame, 1200, y, { size: 19, color: C.good, align: "right", alpha: m }); }
  });
  stamp(S.fRun.toUpperCase(), 1010, 232, seg(t, a2 + 0.7, a2 + 1.2), C.accent, -0.04);
}

function sWays(t, d, cues) {
  title(S.wTitle, seg(t, 0.2, 0.9));
  const rows = [
    [S.w1, S.w1s, S.w1p, at(cues, 1, 4.2), C.good],
    [S.w2, S.w2s, S.w2p, at(cues, 2, 8.4), C.good],
    [S.w3, S.w3s, S.w3p, at(cues, 3, 11.5), C.warn],
  ];
  rows.forEach(([head, sub, state, a, color], i) => {
    const k = outCubic(seg(t, a, a + 0.6)), y = 250 + i * 122;
    rule(80, y - 52, 1200, C.ink, seg(t, a - 0.2, a + 0.6));
    text((i + 1) + ".", 80, y + (1 - k) * 10, { size: 46, font: SERIF, color: C.warn, alpha: k });
    text(head, 150, y - 8 + (1 - k) * 10, { size: 31, weight: 700, font: SERIF, color: C.ink, alpha: k });
    text(sub, 150, y + 28, { size: 20, color: C.soft, alpha: seg(t, a + 0.25, a + 0.8) });
    const w = measure(state, 16, 500, MONO) + 26, m = seg(t, a + 0.5, a + 1);
    ctx.save();
    ctx.globalAlpha *= m;
    ctx.strokeStyle = color; ctx.lineWidth = 1.5;
    ctx.strokeRect(1200 - w, y - 28, w, 34);
    text(state, 1200 - w / 2, y - 5, { size: 16, weight: 500, font: MONO, color: color, align: "center" });
    ctx.restore();
  });
  rule(80, 250 + 3 * 122 - 52, 1200, C.ink, seg(t, at(cues, 3, 11.5) + 0.3, at(cues, 3, 11.5) + 1));
}

function sPulls(t, d, cues) {
  const a1 = at(cues, 1, 5.5), a2 = at(cues, 2, 9.5), a3 = at(cues, 3, 15);
  title(S.qTitle, seg(t, 0.2, 0.9));

  // The change: one page of documentation.
  const k0 = seg(t, 0.5, 1.1);
  text(S.qPull, 80, 212, { size: 18, color: C.faint, alpha: k0 });
  rule(80, 226, 380, C.ink, seg(t, 0.5, 1.3));
  track(96, 262, 30, 0.2, C.accent, seg(t, 0.9, 1.4), 3.6);
  text(S.qFile, 126, 272, { size: 22, font: MONO, color: C.warn, alpha: seg(t, 0.9, 1.4) });
  text(S.qEdited, 380, 272, { size: 16, color: C.warn, align: "right", alpha: seg(t, 1.2, 1.7) });
  rule(80, 290, 380, C.line, seg(t, 0.9, 1.5));

  // The plan: a first job.
  const kp = outCubic(seg(t, 1.6, 2.2));
  arrow(396, 262, 476, 262, seg(t, 1.4, 1.9), C.faint);
  panel(490, 222, 190, 80, { r: 3, fill: C.term, stroke: false, alpha: kp });
  text(S.qPlan, 585, 272, { size: 30, weight: 500, font: MONO, color: C.termInk, align: "center", alpha: kp });
  text(S.qPlanS, 585, 332, { size: 16, color: C.faint, align: "center", alpha: seg(t, 2.0, 2.6) });

  // The jobs: two never start, one runs.
  const jobs = [[S.qJ1, 0], [S.qJ2, 0], [S.qJ3, 1]];
  jobs.forEach(([name, runs], i) => {
    const a = a1 + i * 0.55, k = outCubic(seg(t, a, a + 0.5)), y = 214 + i * 62;
    arrow(694, 262, 776, y + 22, seg(t, a - 0.3, a + 0.2), C.faint);
    ctx.save();
    ctx.globalAlpha *= k;
    if (!runs) ctx.setLineDash([5, 5]);
    ctx.strokeStyle = runs ? C.accent : C.good; ctx.lineWidth = runs ? 2.5 : 1.5;
    ctx.strokeRect(790, y, 410, 46);
    ctx.restore();
    text(name, 812, y + 31, { size: 23, weight: 500, font: MONO, color: runs ? C.warn : C.soft, alpha: k });
    text(runs ? S.qRuns : S.qNot, 1182, y + 30, { size: 19, weight: runs ? 600 : 400, color: runs ? C.warn : C.good, align: "right", alpha: seg(t, a + 0.3, a + 0.8) });
  });

  // A whole job, watched from the outside.
  rule(80, 452, 1200, C.ink, seg(t, a2 - 0.2, a2 + 0.6));
  const kw = seg(t, a2, a2 + 0.6);
  track(100, 506, 40, 0, C.ink, kw, 3.6);
  text(S.qWatch, 140, 504, { size: 31, weight: 700, font: SERIF, color: C.ink, alpha: kw });
  text(S.qWatchS, 140, 544, { size: 21, color: C.soft, alpha: seg(t, a2 + 0.6, a2 + 1.2) });

  // Measured: starts of a long job, against the filter it replaces. To scale.
  const x0 = 870, unit = 215 / 137;
  text(S.qReal, 700, 488, { size: 15, font: MONO, color: C.faint, alpha: seg(t, a3, a3 + 0.5) });
  [[S.qHand, S.qHandV, 137, C.faint, 0.3], [S.qIch, S.qIchV, 110, C.accent, 1.6]].forEach(([name, value, n, color, off], i) => {
    const k = outCubic(seg(t, a3 + off, a3 + off + 0.9)), y = 506 + i * 40;
    text(name, 700, y + 19, { size: 17, color: C.soft, alpha: seg(t, a3 + off - 0.1, a3 + off + 0.4) });
    panel(x0, y, unit * n * k, 24, { r: 0, fill: color, stroke: false });
    text(value, x0 + unit * n * k + 10, y + 18, { size: 16, weight: 600, font: MONO, color: i ? C.warn : C.ink, alpha: seg(t, a3 + off + 0.7, a3 + off + 1.1) });
  });
}

function sProof(t, d, cues) {
  const a1 = at(cues, 1, 4.4), a2 = at(cues, 2, 8.4);
  title(S.mTitle, seg(t, 0.2, 0.9));
  // The audit: every skip run again.
  const k = outCubic(seg(t, 1.0, a1 + 1.6));
  text(Math.round(8126 * k).toLocaleString("en-US"), 80, 290, { size: 124, weight: 700, font: SERIF, color: C.ink, alpha: seg(t, 0.8, 1.3) });
  text(S.mSkips, 84, 334, { size: 23, color: C.soft, alpha: seg(t, 1.0, 1.6) });
  text(S.mCond, 84, 366, { size: 15, font: MONO, color: C.faint, alpha: seg(t, 1.2, 1.8) });
  const z = seg(t, a1 + 1.7, a1 + 2.3);
  text(S.mZero, 900, 290 + (1 - outBack(z)) * 20, { size: 124, weight: 700, font: SERIF, color: C.good, alpha: clamp(z * 2) });
  text(S.mWrong, 990, 290, { size: 44, font: SERIF, color: C.good, alpha: z });

  // The run on main, to scale.
  const y = 446, x0 = 240, wmax = 880;
  rule(80, y - 44, 1200, C.ink, seg(t, a2 - 0.3, a2 + 0.5));
  text(S.mRun, 80, y - 14, { size: 17, font: MONO, color: C.faint, alpha: seg(t, a2, a2 + 0.5) });
  const kb = outCubic(seg(t, a2 + 0.2, a2 + 1.3)), ka = outCubic(seg(t, a2 + 2.6, a2 + 3.1));
  text(S.mBefore, 80, y + 34, { size: 19, color: C.soft, alpha: seg(t, a2 + 0.1, a2 + 0.6) });
  panel(x0, y + 14, wmax * kb, 28, { r: 0, fill: C.faint, stroke: false });
  text(S.mB, x0 + wmax * kb + 14, y + 35, { size: 21, weight: 600, font: MONO, color: C.ink, alpha: seg(t, a2 + 1.1, a2 + 1.5) });
  text(S.mAfter, 80, y + 88, { size: 19, color: C.soft, alpha: seg(t, a2 + 2.4, a2 + 2.9) });
  panel(x0, y + 68, Math.max(wmax * (17 / 360) * ka, ka > 0 ? 3 : 0), 28, { r: 0, fill: C.accent, stroke: false });
  text(S.mA, x0 + wmax * (17 / 360) + 14, y + 89, { size: 21, weight: 600, font: MONO, color: C.warn, alpha: seg(t, a2 + 2.9, a2 + 3.3) });
}

function sLimits(t, d, cues) {
  const a1 = at(cues, 1, 2.2), a2 = at(cues, 2, 7.9);
  title(S.lTitle, seg(t, 0.2, 0.9));
  text(S.lCond, 80, 160, { size: 15, font: MONO, color: C.faint, alpha: seg(t, 0.6, 1.2) });
  const x0 = 260, unit = 400;
  const rows = [
    [S.lPlain, S.lPlainV, 1, 1, 0.9, C.faint],
    [S.lE, S.lEV, 1.3, 1.3, a1 + 1.4, C.good],
    [S.lS, S.lSV, 1.8, 2, a1 + 3.6, C.accent],
  ];
  rows.forEach(([name, value, lo, hi, a, color], i) => {
    const k = outCubic(seg(t, a, a + 0.9)), y = 236 + i * 84;
    text(name, 80, y + 24, { size: 23, weight: 500, font: i ? MONO : INTER, color: C.ink, alpha: seg(t, a - 0.1, a + 0.4) });
    panel(x0, y, unit * lo * k, 34, { r: 0, fill: color, stroke: false });
    if (hi > lo) {  // the range between runners, hatched
      ctx.save();
      ctx.globalAlpha *= seg(t, a + 0.7, a + 1.2);
      ctx.strokeStyle = color; ctx.lineWidth = 2;
      for (let x = x0 + unit * lo + 4; x < x0 + unit * hi; x += 7) { ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x, y + 34); ctx.stroke(); }
      ctx.restore();
    }
    text(value, x0 + unit * hi * k + 16, y + 25, { size: 23, weight: 600, font: MONO, color: C.ink, alpha: seg(t, a + 0.7, a + 1.1) });
  });
  line([[x0 + unit, 216], [x0 + unit, 458]], C.ink, 1, seg(t, 1.2, 1.8), [3, 5]);

  rule(80, 500, 1200, C.ink, seg(t, a2 - 0.2, a2 + 0.6));
  track(98, 536, 30, 0.2, C.accent, seg(t, a2, a2 + 0.5), 3.6);
  text(S.lCoupled, 128, 546, { size: 25, font: SERIF, color: C.ink, alpha: seg(t, a2, a2 + 0.6) });
  stamp(S.lStamp, 1070, 538, seg(t, a2 + 2.6, a2 + 3.1), C.accent, -0.05);
}

function sStart(t, d, cues) {
  const a1 = at(cues, 1, 6.2);
  title(S.sTitle, seg(t, 0.2, 0.9));
  const px = 80, py = 170, pw = 640, ph = 330;
  panel(px, py, pw, ph, { r: 3, fill: C.term, stroke: false, alpha: seg(t, 0.3, 0.8) });
  const rows = [
    ["- id: ichnos", C.termInk], ["  uses: mmornati/ichnos@v0", C.termInk], ["  with:", C.termInk],
    ["    passed-in-pull-request: |", "#e8a48e"], ["      Unit tests", "#a9cfc9"], ["      End-to-end", "#a9cfc9"],
    ["- if: steps.ichnos.outputs.seen != 'true'", C.termInk], ["  run: pnpm test", C.termInk],
  ];
  rows.forEach(([r, color], i) => {
    const a = 0.6 + i * 0.32, k = seg(t, a, a + 0.45);
    text(typed(r, k), px + 26, py + 48 + i * 35, { size: 20, font: MONO, color: color, alpha: clamp(k * 3) });
  });
  [S.s1, S.s2, S.s3].forEach((s, i) => {
    const a = 1.6 + i * 1.25, k = seg(t, a, a + 0.5), y = 230 + i * 78;
    check(790, y - 8, 11, C.good, k);
    text(s, 824, y, { size: 27, font: SERIF, color: C.ink, alpha: k });
  });

  // Follow the tracks.
  const k1 = seg(t, a1, a1 + 0.6);
  text(S.sUrl, 80, 560, { size: 25, weight: 500, font: MONO, color: C.warn, alpha: k1 });
  text(S.sOpen, 80, 590, { size: 16, color: C.faint, alpha: seg(t, a1 + 0.3, a1 + 0.9) });
  for (let i = 0; i < 9; i++) {
    const a = a1 + 0.5 + i * 0.22;
    track(560 + i * 76, 566 + (i % 2 ? 12 : -12), 34, Math.PI / 2 + (i % 2 ? 0.14 : -0.14), i === 8 ? C.accent : C.soft, seg(t, a, a + 0.3), 3.6);
  }
}

VIDEO.create({
  title: { en: "Ichnos, explained" },
  kicker: { en: "Skip CI work whose inputs did not change" },
  langs: ["en"],
  theme: {
    bg: "#d8d9d2", bg2: "#d8d9d2", panel: "#f2f2ec", panel2: "#e7e8e0", line: "#b9bbb0",
    ink: "#1d1a16", soft: "#453e35", faint: "#62594c", accent: "#b3391f", accent2: "#2c5f63",
    good: "#2c5f63", warn: "#8f2a14", bad: "#b3391f", deep: "#262019", term: "#262019", termInk: "#efe7d6",
  },
  strings: STR,
  background: paper,
  fonts: ['700 20px "Cardo"', '400 20px "Cardo"'],
  poster: "rule",
  scenes: { problem: sProblem, rule: sRule, footprint: sFootprint, ways: sWays, pulls: sPulls, proof: sProof, limits: sLimits, start: sStart },
});
