// SPDX-FileCopyrightText: 2026 missing-foss
//
// SPDX-License-Identifier: AGPL-3.0-or-later

// @ts-check
const { test, expect } = require("@playwright/test");
const { trackFetches, settled } = require("../support/settle");

// At phone width no page is wider than the screen: every route, and every
// Administration and Profile tab with its sections open, at 360 and 412 CSS
// px, in English and in French (the longer strings). A failure names the page
// and the elements that reach past the right edge, widest first.

const WIDTHS = [360, 412];
const LOCALES = ["en-GB", "fr-FR"];

const ARTIST = "Cassia Wren";
const ALBUMS = [
  { album: "Hedgerow and the Long Field Recordings", year: 2019, track_count: 9 },
  { album: "Studies", year: 2021, track_count: 4 },
];
const TRACKS = [
  { id: 11, artist: ARTIST, title: "Hedgerow", album: ALBUMS[0].album, track_number: 1, disc_number: 1, duration: 245 },
  { id: 12, artist: ARTIST, title: "A rather longer title for the second song", album: ALBUMS[0].album,
    track_number: 2, disc_number: 1, duration: 61 },
];
const PLAYLISTS = [
  { id: 71, title: "Garden mix", source_provider: "trobar", is_own: 1, track_count: 3, matched_count: 3 },
  { id: 72, title: "From the shop, a long playlist title", source_provider: "tidal", is_own: 0,
    owner_username: "bob", track_count: 3, matched_count: 2 },
];
const MA_ACCOUNTS = {
  status: "ok",
  users: [{ id: 2, username: "alice" }, { id: 3, username: "bob" }],
  accounts: [
    { instance_id: "tidal--a1", domain: "tidal", name: "alice-music", owner_user_id: 2, playlists: 38 },
    { instance_id: "tidal--b2", domain: "tidal", name: "bob.listens", owner_user_id: null, playlists: 12 },
  ],
};

// Home's widgets. Long album titles on purpose: a cover grid's caption is what
// would push a card wider than the screen.
const LONG_ALBUM = "Songs from the Lighthouse Keeper's Cottage, Remastered and Expanded Edition";
const albumRow = (artist, album, extra) => ({ artist, album, library_artist: artist, library_album: album,
  image_url: null, source: "recent", ...extra });
const RECENTLY_ADDED = [
  albumRow("Orrery", LONG_ALBUM, { added_at: "2026-12-01 10:00:00" }),
  albumRow("Velvet Tide", "Undertow", { added_at: "2026-11-20 10:00:00" }),
  albumRow("Cinder & Ash", "Kindling", { added_at: "2026-11-02 10:00:00" }),
];
const RECENTLY_RELEASED = [
  albumRow("Glass Meridian", "Latitude and Longitude, Live at the Harbour Hall", { released_at: "2026-11-14" }),
  albumRow("Low Orbit", "Night Drive", { released_at: "2026-10-03" }),
];
const SUGGESTIONS = {
  sources: { lastfm: "ok" },
  items: [
    albumRow("Driftglass", "A Suggestion with a Rather Long Title of Its Own", { source: "lastfm" }),
    albumRow("Saltmarsh Choir", "Estuary", { source: "lastfm-recent" }),
  ],
};
const MOST_PLAYED = {
  sources: { lastfm: "ok" },
  items: [
    { artist: "Orrery", album: LONG_ALBUM, playcount: 212 },
    { artist: "Velvet Tide", album: "Undertow", playcount: 97 },
  ],
};
const LIBRARY_STATS = {
  total_tracks: 4812, total_duration_seconds: 1261440,
  by_codec: { flac: { tracks: 3120, bytes: 98e9 }, mp3: { tracks: 1204, bytes: 9e9 },
    opus: { tracks: 310, bytes: 1.2e9 }, m4a: { tracks: 178, bytes: 1.4e9 } },
  by_decade: { "1960s": 140, "1970s": 610, "1990s": 1200, "2010s": 1900, "2020s": 962 },
};

// Status: its health lists (all opened), source health and jobs.
const LONG_PATH = "Orrery/Songs from the Lighthouse Keeper's Cottage (Remastered and Expanded Edition)/"
  + "Disc 2/14 - An Unusually Long Track Title That Goes On and On.flac";
const HEALTH = {
  unmatched_playlist_tracks: { count: 2, items: [
    { artist: "Velvet Tide", title: "A rather longer title for a song nobody has", playlist: "From the shop, a long playlist title" },
    { artist: null, title: "Untitled", playlist: "Garden mix" }] },
  unknown_tags: { count: 1, items: [{ relative_path: LONG_PATH }] },
  duplicates: { count: 1, items: [{ artist: "Orrery", album: LONG_ALBUM, title: "Perihelion", track_no: 3, count: 2,
    paths: [LONG_PATH, LONG_PATH.replace("Disc 2", "Disc 1")] }] },
  fingerprint_failed: { count: 1, items: [{ artist: "Low Orbit", title: "Night Drive", relative_path: LONG_PATH,
    reason: "Error decoding the audio source (Invalid data found when processing input)", reason_kind: "damaged",
    first_at: "2026-12-10 04:00:00", last_at: "2026-12-12 04:00:00", tried_again: true, waits_for_change: true }],
    damaged: { count: 1, items: [{ artist: "Low Orbit", title: "Morning Drive", relative_path: LONG_PATH,
      reason: "Error decoding the audio source (Invalid data found when processing input)", reason_kind: "damaged",
      first_at: "2026-12-10 04:00:00" }] } },
  unidentified_fingerprints: { count: 1, items: [{ artist: "Cinder & Ash", title: "Kindling", relative_path: LONG_PATH }] },
  item_limit: 200, data_dir_network_fs: null, last_scan_finished_at: "2026-12-12 04:00:00",
  last_scan_from_folder: null, exposure_warning: null, exposure_peer_count: null,
};
const SOURCE_HEALTH = { alert_runs: 3, alert_hours: 12, sources: [
  { kind: "linked_account", provider: "tidal", account: "alice-music-with-a-long-name", runs: 0, failing_since: null,
    reason: null, last_success_at: "2026-12-12 10:00:00", alerting: false },
  { kind: "linked_account", provider: "spotify", account: "bob.listens", runs: 4, failing_since: "2026-12-11 08:00:00",
    reason: "The service refused the stored sign-in; reconnect the account from Profile", last_success_at: "2026-12-10 10:00:00",
    alerting: true },
] };
const JOBS = { counts: { running: 1, queued: 1, failed: 1 }, jobs: [
  { id: 901, type: "fingerprint_backfill", state: "running", attempts: 0, last_error: null, result: null,
    progress: { phase: "reading", done: 1200, total: 4812 }, created_at: "2026-12-13 06:00:00",
    started_at: "2026-12-13 06:00:01", finished_at: null, cancelling: false },
  { id: 902, type: "playlist_sync", state: "queued", attempts: 0, last_error: null, result: null, progress: null,
    created_at: "2026-12-13 06:01:00", started_at: null, finished_at: null, cancelling: false },
  { id: 903, type: "lidarr_requests", state: "failed", attempts: 3,
    last_error: "OSError: [Errno 28] No space left on device: '/data/covers/small/" + "0123456789abcdef".repeat(4) + ".webp'",
    result: { warmed: 1840, skipped_without_cover: 212, failed_paths: [LONG_PATH] }, progress: null,
    created_at: "2026-12-13 05:00:00", started_at: "2026-12-13 05:00:01", finished_at: "2026-12-13 05:20:00",
    cancelling: false },
] };

// Admin > Mirrors: two targets, a playlist short on one and overwritten on both.
const mirrorTarget = (key, over) => ({ key, kind: key === "lidarr" ? "request" : "mirror", configured: false,
  state: null, detail_code: null, detail: null, count: 0, ...over });
const MIRRORS = {
  lidarr_request_configured: false,
  targets: [mirrorTarget("filesystem", { configured: true, state: "ok", where: "/mirror" }),
    mirrorTarget("subsonic"), mirrorTarget("jellyfin", { configured: true, state: "ok", where: "http://jellyfin.example:8096" }),
    mirrorTarget("emby"), mirrorTarget("lidarr")],
  playlists: [{
    id: 72, title: "From the shop, a long playlist title", matched: 41, total: 48,
    mirror_enabled: true, mirror_filename: "From the shop, a long playlist title.m3u",
    mirror_last_written_at: "2026-12-12 04:10:00",
    jellyfin_mirror_enabled: true, jellyfin_mirror_remote_id: "0123456789abcdef0123456789abcdef",
    jellyfin_mirror_last_written_at: "2026-12-12 04:10:00",
    coverage: { jellyfin: { on_target: 44, total: 48, lacked: 3, refused: 1, history: [46, 45, 44] } },
    overwrites: { jellyfin: { discarded: 2, restored: 1 }, filesystem: { discarded: 1, restored: 0 } },
  }],
};
const MIRROR_RUN = {
  run_at: "2026-12-12 04:10:00", total: 48, on_target: 44, lacked: 3, refused: 1, list_max: 100,
  missing: [
    { artist: "Saltmarsh Choir", title: "A rather longer title for a song the target never had", reason: "lacked" },
    { artist: "Orrery", title: "Perihelion (Extended Mix by Someone with a Long Name)", reason: "lacked" },
    { artist: "Velvet Tide", title: "Undertow", reason: "refused" }],
  discarded: 2, restored: 1, overwritten: [
    { artist: "Velvet Tide", title: "A rather longer title, added there and removed here", change: "discarded" },
    { artist: "Orrery", title: "Perihelion", change: "discarded" },
    { artist: "Cinder & Ash", title: "Kindling", change: "restored" }],
};

// Selections, one of each kind. Rows only: their writes are never sent.
const SELECTIONS = [
  { id: 1, type: "album", target: `Orrery||${LONG_ALBUM}`, created_by_username: "alice", device_ids: "", album_tracks: 14 },
  { id: 2, type: "album", target: "Low Orbit||Night Drive", created_by_username: "bob", device_ids: "",
    appears_on: { album_artist: "Various Artists", tracks: 2, of: 14 } },
  { id: 3, type: "artist", target: "Saltmarsh Choir and the Estuary Strings Ensemble", created_by_username: "alice", device_ids: "" },
  { id: 4, type: "playlist", target: "72", created_by_username: "bob", device_ids: "" },
];
// Selections by device: what each device holds, and what waits in the basket for it.
const DEVICE_CONTENTS = {
  items: [
    { selection_id: 1, type: "album", target: `Orrery||${LONG_ALBUM}`, artist: "Orrery", title: LONG_ALBUM,
      tracks: 14, pending: 3, bytes: 612e6, created_by_username: "alice", mine: true },
    { selection_id: 3, type: "artist", target: SELECTIONS[2].target, artist: null, title: SELECTIONS[2].target,
      tracks: 120, pending: 0, bytes: 4.1e9, created_by_username: "bob", mine: false },
    { selection_id: 4, type: "playlist", target: "72", artist: null, title: PLAYLISTS[1].title,
      tracks: 3, pending: 0, bytes: 31e6, created_by_username: "alice", mine: true },
  ],
  waiting: [{ basket_item_id: 5, type: "album", target: "Low Orbit||Night Drive", artist: "Low Orbit", title: "Night Drive" }],
};

/** The page's width against the viewport, and what reaches past its right edge. */
function measure(page) {
  return page.evaluate(() => {
    const vw = window.innerWidth;
    const describe = (e) => {
      let s = e.tagName.toLowerCase();
      if (e.id) s += "#" + e.id;
      const data = [...e.attributes].map((a) => a.name).filter((n) => n.startsWith("data-"));
      if (data.length) s += "[" + data[0] + "]";
      const cls = (e.getAttribute("class") || "").trim().split(/\s+/).filter(Boolean).slice(0, 4);
      if (cls.length) s += "." + cls.join(".");
      const text = (e.textContent || "").trim().replace(/\s+/g, " ").slice(0, 40);
      return text ? `${s} "${text}"` : s;
    };
    const over = [];
    for (const e of document.body.querySelectorAll("*")) {
      if (!e.getClientRects().length) continue;
      const r = e.getBoundingClientRect();
      if (r.right <= vw + 0.5) continue;
      // Skip what an ancestor clips, or scrolls inside its own box.
      let clipped = false;
      for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) {
        const ov = getComputedStyle(p).overflowX;
        if (ov !== "visible" && p.getBoundingClientRect().right <= vw + 0.5) { clipped = true; break; }
      }
      if (clipped) continue;
      over.push({ el: describe(e), right: Math.round(r.right), width: Math.round(r.width) });
    }
    // Innermost offenders first: an element whose child already overflows adds nothing.
    over.sort((a, b) => b.right - a.right);
    // Selects whose chosen option is wider than the box shows.
    const ctx = document.createElement("canvas").getContext("2d");
    const cut = [];
    for (const s of document.body.querySelectorAll("select")) {
      if (!s.getClientRects().length || s.selectedIndex < 0) continue;
      const cs = getComputedStyle(s);
      ctx.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
      const text = s.options[s.selectedIndex].text;
      const room = s.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
      if (ctx.measureText(text).width > room + 1) cut.push(`${describe(s).split(" ")[0]} "${text}"`);
    }
    return { scrollWidth: document.documentElement.scrollWidth, vw, over: over.slice(0, 6), cut };
  });
}

// A crowded device list, whatever ran before this spec and without
// registering anything on the shared instance: the Selections views have
// failed only with many devices (a request per device re-sent on every
// answer, tables wider than the screen, names truncated to nothing). The page
// sees EXTRA_DEVICES copies of the test's own device; their per-device
// requests are answered as the real one's. Returns the count of contents
// requests per device id, filled in as the page asks.
const EXTRA_DEVICES = 25;
async function crowd(page, device) {
  await page.route("**/api/devices", async (r) => {
    if (r.request().method() !== "GET") return r.fallback();
    const res = await r.fetch();
    const list = await res.json();
    const own = list.find((d) => d.id === device.id);
    const extras = Array.from({ length: EXTRA_DEVICES }, (_, i) =>
      ({ ...own, id: 900000 + i, name: `phone-width-extra-${i}` }));
    return r.fulfill({ response: res, json: [...list, ...extras] });
  });
  await page.route(/\/api\/devices\/9\d{5}(\/|$)/, (r) => r.fallback({
    url: r.request().url().replace(/\/api\/devices\/9\d{5}/, `/api/devices/${device.id}`) }));
  const asked = {};
  page.on("request", (req) => {
    const m = new URL(req.url()).pathname.match(/^\/api\/devices\/(\d+)\/contents$/);
    if (m) asked[m[1]] = (asked[m[1]] || 0) + 1;
  });
  return asked;
}

async function mocks(page) {
  await page.route("**/api/library/artists", (r) => r.fulfill({ json: [
    { artist: ARTIST, track_count: 13, album_count: 2 }, { artist: "Driftglass", track_count: 4, album_count: 1 }] }));
  await page.route(/\/api\/library\/albums\?/, (r) => r.fulfill({ json: ALBUMS }));
  await page.route(/\/api\/library\/album-tracks\?/, (r) => r.fulfill({ json: TRACKS }));
  await page.route("**/api/provider/playlists", (r) => r.request().method() === "GET" ? r.fulfill({ json: PLAYLISTS }) : r.fallback());
  await page.route("**/api/provider/playlists/*/tracks", (r) => r.fulfill({ json: { tracks: TRACKS.map((t, i) => ({ ...t, entry_id: i + 1, track_id: t.id })) } }));
  await page.route("**/api/provider/playlists/*/devices", (r) => r.fulfill({ json: [] }));
  await page.route("**/api/admin/music-assistant/accounts", (r) => r.fulfill({ json: MA_ACCOUNTS }));
  // Home: a Last.fm name so Most played shows, with its status answered here
  // rather than asked of Last.fm.
  await page.route("**/api/profile", async (r) => {
    if (r.request().method() !== "GET") return r.fallback();
    const res = await r.fetch();
    return r.fulfill({ response: res, json: { ...(await res.json()), lastfm_username: "alice-listens" } });
  });
  await page.route("**/api/lastfm/status", (r) =>
    r.fulfill({ json: { configured: true, ok: true, refused: null, fallback: false } }));
  await page.route("**/api/library/stats", (r) => r.fulfill({ json: LIBRARY_STATS }));
  await page.route(/\/api\/library\/recently-added\?/, (r) => r.fulfill({ json: RECENTLY_ADDED }));
  await page.route(/\/api\/library\/recently-released\?/, (r) => r.fulfill({ json: RECENTLY_RELEASED }));
  await page.route(/\/api\/suggestions\?/, (r) => r.fulfill({ json: SUGGESTIONS }));
  await page.route(/\/api\/suggestions\/most-played\?/, (r) => r.fulfill({ json: MOST_PLAYED }));
  await page.route("**/api/selections", (r) => r.request().method() === "GET" ? r.fulfill({ json: SELECTIONS }) : r.fallback());
  await page.route("**/api/devices/*/contents", (r) => r.fulfill({ json: DEVICE_CONTENTS }));
  await page.route("**/api/admin/health", (r) => r.fulfill({ json: HEALTH }));
  await page.route("**/api/admin/source-health", (r) => r.fulfill({ json: SOURCE_HEALTH }));
  await page.route("**/api/admin/jobs", (r) => r.request().method() === "GET" ? r.fulfill({ json: JOBS }) : r.fallback());
  await page.route("**/api/admin/mirrors", (r) => r.fulfill({ json: MIRRORS }));
  await page.route("**/api/admin/mirrors/*/*/missing", (r) => r.fulfill({ json: MIRROR_RUN }));
}

// Runs fn(app data, fixtures) in the page and waits for it.
const F = { artist: ARTIST, album: ALBUMS[0].album };
const run = (page, fn) => page.evaluate(
  `(${fn})(window.Alpine.$data(document.querySelector("[x-data]")), ${JSON.stringify(F)})`);

// [route, how to get there]. A new tab or sub-tab belongs here.
/** @type {[string, (d: any, f: typeof F) => any][]} */
const PAGES = [
  ["home", (d) => d.goToTab("home")],
  ["library", (d) => d.goToTab("library")],
  ["library: an artist", async (d, f) => { d.goToTab("library"); await d.selectArtist(f.artist); }],
  ["library: an album", async (d, f) => { d.goToTab("library"); await d.openAlbum(f.artist, f.album); }],
  ["playlists", async (d) => { d.goToTab("playlists"); await d.loadPlaylists(); }],
  ["playlists: a playlist", async (d) => {
    d.goToTab("playlists"); await d.loadPlaylists(); await d.openPlaylistPage(d.playlists.find((p) => p.id === 72));
  }],
  ["playlists: gaps", (d) => { d.goToTab("playlists"); d.setSubTab("playlists", "gaps"); }],
  ["selections: by device", async (d) => {
    d.goToTab("selections"); d.syncView = "device"; d.setAllSyncDevices(true);
    await Promise.all(d.syncDevices().map((dev) => d.loadSyncContents(dev.id)));
  }],
  ["selections: albums", (d) => { d.goToTab("selections"); d.syncView = "item"; d.setSubTab("selections", "albums"); }],
  ["selections: artists", (d) => { d.goToTab("selections"); d.syncView = "item"; d.setSubTab("selections", "artists"); }],
  ["selections: playlists", (d) => { d.goToTab("selections"); d.syncView = "item"; d.setSubTab("selections", "playlists"); }],
  ["suggestions", (d) => d.goToTab("lastfm")],
  ["status", (d) => {
    d.goToTab("status"); d.setSubTab("status", "health");
    for (const k of ["unmatched", "unknown", "dups", "fpfailed", "unidentified"]) d.healthShow[k] = true;
  }],
  ["status: jobs", async (d) => { d.goToTab("status"); d.setSubTab("status", "jobs"); await d.loadJobs(); }],
  ["devices", async (d) => { d.goToTab("devices"); await d.loadDevices(); }],
  ["profile: prefs", (d) => { d.goToTab("profile"); d.setSubTab("profile", "prefs"); }],
  ["profile: account", (d) => { d.goToTab("profile"); d.setSubTab("profile", "account"); }],
  ["profile: integrations", (d) => { d.goToTab("profile"); d.setSubTab("profile", "integrations"); }],
  ["admin: configuration", (d) => { d.goToTab("admin"); d.setSubTab("admin", "config"); d.setAllSections("config", true); }],
  ["admin: configuration, Music Assistant", async (d) => {
    d.goToTab("admin"); d.setSubTab("admin", "config");
    d.adminConfig.provider = "music_assistant";
    d.adminConfig.music_assistant_url = "http://ma.example:8095";
    d.setAllSections("config", true);
    await d.loadMaAccounts();
  }],
  ["admin: mirrors", async (d) => {
    d.goToTab("admin"); d.setSubTab("admin", "mirrors"); await d.loadMirrors();
    const p = d.mirrors.playlists[0];
    for (const [key, part] of [["jellyfin"], ["jellyfin", "ow"], ["filesystem", "ow"]]) {
      if (!d.mirrorMissing[p.id + ":" + key + (part ? ":" + part : "")]?.open) await d.toggleMirrorMissing(p, key, part);
    }
  }],
  ["admin: users", (d) => { d.goToTab("admin"); d.setSubTab("admin", "users"); d.setAllSections("users", true); }],
  ["about", (d) => d.goToTab("about")],
];

// PAGES in parts of at most 8, every page in exactly one. "selections: by
// device", the one page that loads each device's contents, opens a part, so
// the pages after it in that part would count any contents asked twice.
const BY_DEVICE = PAGES.findIndex(([r]) => r === "selections: by device");
if (BY_DEVICE < 1) throw new Error(`"selections: by device" must be in PAGES, after the first page (at ${BY_DEVICE})`);
const PARTS = [PAGES.slice(0, BY_DEVICE), ...Array.from({ length: Math.ceil((PAGES.length - BY_DEVICE) / 8) },
  (_, i) => PAGES.slice(BY_DEVICE + i * 8, BY_DEVICE + i * 8 + 8))];

const selectionsSection = (page) => page.locator("[data-sync-by-item]");

// What each filled route must show before it is measured, so it is never measured empty.
const SHOWS = {
  "library: an artist": (page) => page.getByText(ALBUMS[0].album).first(),
  "library: an album": (page) => page.getByText(TRACKS[1].title).first(),
  "playlists": (page) => page.getByText(PLAYLISTS[1].title).first(),
  "playlists: a playlist": (page) => page.locator("[data-playlist-page]"),
  // This spec's own card, by id: other specs' cards list it in a hidden <option>.
  "devices": (page, ctx) => page.locator(`[data-testid="device-card"][data-device-id="${ctx.deviceId}"]`)
    .locator('span[x-text="d.name"]', { hasText: "phone-width-device" }),
  "admin: configuration, Music Assistant": (page) => page.locator("[data-ma-account]").last(),
  "home": (page) => page.locator(`section[x-show="tab==='home'"]`).getByText(LONG_ALBUM).first(),
  "selections: by device": (page) => page.locator("[data-sync-by-device]").getByText(LONG_ALBUM).first(),
  "selections: albums": (page) => selectionsSection(page).getByText(LONG_ALBUM).first(),
  "selections: artists": (page) => selectionsSection(page).getByText(SELECTIONS[2].target).first(),
  "selections: playlists": (page) => selectionsSection(page).getByText(PLAYLISTS[1].title).first(),
  "status": (page) => page.locator("[data-source-row]").last(),
  "status: jobs": (page) => page.getByText(JOBS.jobs[2].last_error).first(),
  "admin: mirrors": (page) => page.locator("[data-mirror-overwritten]").last(),
};
// ... and, for a few, a second thing further down the page.
const ALSO_SHOWS = {
  "home": (page) => page.locator('canvas[x-ref="mostPlayedChart"]'),
  "status": (page) => page.getByText(HEALTH.duplicates.items[0].paths[1]).first(),
  "admin: mirrors": (page) => page.getByText(MIRROR_RUN.missing[0].title).first(),
};

/** "route: 537 px in a 412 px window; widest: table ..." for each page that is too wide. */
function problems(found) {
  const out = [];
  for (const [route, m] of found) {
    if (m.scrollWidth > m.vw) {
      out.push(`${route}: ${m.scrollWidth} px in a ${m.vw} px window; widest: ${m.over.map((o) => o.el).join(" | ") || "?"}`);
    }
    for (const c of m.cut) out.push(`${route}: select cut: ${c}`);
  }
  return out;
}

for (const locale of LOCALES) {
  for (const width of WIDTHS) {
    test.describe(`${width} px, ${locale}`, () => {
      test.use({ viewport: { width, height: 800 }, locale, extraHTTPHeaders: { "Accept-Language": locale } });

      // The device a test registers, removed after it even when it failed
      // or timed out, so the specs after this one meet the instance as it was.
      let added = [];
      test.afterEach(async ({ page }) => {
        // First let the crowd's route handlers go: one still awaiting the real
        // device list when the page closes reads a disposed response.
        await page.unrouteAll({ behavior: "ignoreErrors" });
        const ids = added;
        added = [];
        for (const id of ids) {
          const gone = await page.request.delete(`/api/devices/${id}`);
          expect(gone.ok(), `DELETE /api/devices/${id}`).toBe(true);
        }
      });

      test("login", async ({ browser }) => {
        const ctx = await browser.newContext({ storageState: { cookies: [], origins: [] },
          viewport: { width, height: 800 }, locale, extraHTTPHeaders: { "Accept-Language": locale } });
        const page = await ctx.newPage();
        await page.goto("/login");
        await expect(page.locator("form")).toBeVisible();
        const found = [["login", await measure(page)]];
        await ctx.close();
        expect(problems(found)).toEqual([]);
      });

      // Mocked as in setup-phone.spec.js, so the shared instance stays set up.
      test("setup", async ({ page }) => {
        await page.route("**/api/setup/status", (r) =>
          r.fulfill({ json: { completed: false, music_root: "/music", music_root_writable: false } }));
        await page.route("**/api/setup/music-root", (r) =>
          r.fulfill({ json: { music_root: "/music", music_root_writable: false } }));
        await page.goto("/setup");
        await expect(page.locator("#setup-musicRoot")).toBeVisible();
        const found = [["setup", await measure(page)]];
        await page.getByRole("button", { name: /^(Continue|Continuer)$/ }).click();
        await expect(page.getByRole("button", { name: "Jellyfin", exact: true })).toBeVisible();
        found.push(["setup: providers", await measure(page)]);
        expect(problems(found)).toEqual([]);
      });

      // In parts: the whole list in one test took 32 s to over 2 min on CI,
      // against its 120 s timeout. Each part has the timeout to itself.
      for (const [part, pages] of PARTS.entries()) test(`every tab, part ${part + 1} of ${PARTS.length}`, async ({ page }) => {
        test.setTimeout(120_000);
        const device = await (await page.request.post("/api/devices", { data: { name: "phone-width-device" } })).json();
        added.push(device.id);
        await mocks(page);
        const contentsAsked = await crowd(page, device);
        await trackFetches(page);
        await page.goto("/#/home");
        await settled(page);
        const found = [];
        for (const [route, go] of pages) {
          await run(page, (d) => { d.albumDialog.open = false; d.closePlaylistPage(); });
          await run(page, go);
          await settled(page);
          if (SHOWS[route]) await expect(SHOWS[route](page, { deviceId: device.id }), route).toBeVisible();
          if (ALSO_SHOWS[route]) await expect(ALSO_SHOWS[route](page), route).toBeVisible();
          found.push([route, await measure(page)]);
        }
        expect(found.map(([r]) => r)).toEqual(pages.map(([r]) => r));
        // One contents request per device: an answer must not make every
        // waiting section ask again.
        expect(Object.entries(contentsAsked).filter(([, n]) => n > 1)).toEqual([]);
        expect(problems(found)).toEqual([]);
      });
    });
  }
}

test.describe("the accounts table on a wide screen", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("stays a table with its header", async ({ page }) => {
    await mocks(page);
    await trackFetches(page);
    await page.goto("/#/home");
    // Administration stays hidden until the profile has been read.
    await settled(page);
    await run(page, PAGES.find(([r]) => r === "admin: configuration, Music Assistant")[1]);
    const table = page.locator("[data-ma-accounts] table");
    await expect(page.locator("[data-ma-account]")).toHaveCount(2);
    await expect(table.locator("thead")).toBeVisible();
    expect(await table.evaluate((t) => getComputedStyle(t).display)).toBe("table");
  });
});
