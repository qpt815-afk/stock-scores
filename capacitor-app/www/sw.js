// 매수타이밍 v2.2 — 서비스워커
const CACHE = "v22-shell-v10";   // v10: 데이터 JSON 을 캐시에 넣던 것을 멈추고, 그동안 쌓인 것은 이전 캐시와 함께 지운다
const SHELL = ["./", "./index.html", "./manifest.json", "./icon-192.png", "./icon-512.png"];
// 점수·캔들·발굴·타이밍·발굴 차트 데이터. 매번 ?t= 를 붙여 받으므로 캐시에 넣으면 주소마다 따로 쌓이기만 한다.
const DATA = /\/(scores|candles|gems|gems_timing|gems_candles)\.json(\?|$)/;

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  if (e.request.method !== "GET") return;
  // 데이터는 항상 네트워크에서 받고 캐시에 넣지 않는다
  if (DATA.test(e.request.url)) {
    e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));
    return;
  }
  // 앱 셸도 네트워크 우선(최신 반영) → 새 버전이 바로 내려감, 오프라인이면 캐시 폴백
  e.respondWith(
    fetch(e.request)
      .then((r) => {
        const copy = r.clone();
        caches.open(CACHE).then((c) => c.put(e.request, copy)).catch(() => {});
        return r;
      })
      .catch(() => caches.match(e.request))
  );
});
