/* videos.js: click-to-play for the Film & TV page's video cards.
 *
 * Ported from thearchv.ca's src/components/videos.ts (founder, 3 Dec 2026: the Film & TV tab
 * links to @jobankole "the same way thearchv.ca links to its YouTube").
 *
 * Every card is server-rendered by tools/build-pages.py: a plain link to the video on YouTube
 * holding our own copy of the thumbnail. With no JS that link is the whole behaviour and nothing
 * on the page has spoken to Google. A plain click swaps the thumbnail for YouTube's embedded
 * player in privacy-enhanced mode; that click is the first moment anything loads from YouTube.
 * A click with a modifier key, or any button but the primary one, is left alone.
 *
 * YouTube's embed rules kept here: the plain iframe (no IFrame API), never under 200x200, nothing
 * drawn over it, one player at a time, autoplay only after the visitor's own click, referrer
 * policy left alone. The iframe is never inside the link.
 *
 * The origin below is the one film-tv/index.html's CSP frame-src names (FRAME_ORIGIN in
 * tools/build-pages.py). Change one, change both.
 */
(function () {
  "use strict";
  var EMBED_ORIGIN = "https://www.youtube-nocookie.com";
  var ID_RE = /^[A-Za-z0-9_-]{11}$/;
  var playing = null;

  function stop(restoreFocus) {
    if (!playing) return;
    var p = playing;
    playing = null;
    p.player.remove();
    p.close.remove();
    p.card.classList.remove("is-playing");
    if (restoreFocus) p.link.focus();
  }

  function play(card, link) {
    var id = card.getAttribute("data-video-id") || "";
    if (!ID_RE.test(id)) return;
    stop(false);
    var titleEl = link.querySelector(".video-card__title");
    var frame = document.createElement("iframe");
    frame.src = EMBED_ORIGIN + "/embed/" + id + "?autoplay=1&playsinline=1&rel=0";
    frame.title = (titleEl && titleEl.textContent.trim()) || "Video";
    frame.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen";
    frame.allowFullscreen = true;

    var player = document.createElement("div");
    player.className = "video-card__player";
    player.appendChild(frame);

    var close = document.createElement("button");
    close.type = "button";
    close.className = "video-card__close";
    close.textContent = "Close player";
    close.addEventListener("click", function () { stop(true); });

    card.classList.add("is-playing");
    card.insertBefore(player, card.firstChild);
    card.appendChild(close);
    playing = { card: card, player: player, close: close, link: link };
    player.scrollIntoView({ block: "nearest", inline: "nearest" });
    frame.focus({ preventScroll: true });
  }

  function init() {
    var section = document.getElementById("videos");
    if (!section) return;
    section.addEventListener("click", function (ev) {
      if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
      var target = ev.target instanceof Element ? ev.target : null;
      var link = target && target.closest("a[data-video-play]");
      if (!link) return;
      var card = link.closest(".video-card");
      if (!card || !ID_RE.test(card.getAttribute("data-video-id") || "")) return;
      if (card.classList.contains("is-playing")) return;
      ev.preventDefault();
      play(card, link);
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
