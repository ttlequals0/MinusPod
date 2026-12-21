(function () {
  'use strict';
  var NAME_TIMEOUT_MS = 3000;
  var token = location.pathname.split('/').filter(Boolean).pop();
  var statusEl = document.getElementById('status');
  var helpEl = document.getElementById('help');
  var listEl = document.getElementById('feeds');
  var apiRoot = new URL('../api/v1/app/pairing/' + encodeURIComponent(token), location.href).href;
  var isIos = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

  function join(base, path) {
    return base.replace(/\/+$/, '') + path;
  }

  function nameReachable(data) {
    if (!data.nameBase) return Promise.resolve(false);
    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, NAME_TIMEOUT_MS);
    return fetch(join(data.nameBase, data.healthPath), { mode: 'no-cors', cache: 'no-store', signal: controller.signal })
      .then(function () { return true; }, function () { return false; })
      .then(function (ok) { clearTimeout(timer); return ok; });
  }

  function copyText(text, anchor) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(function () { return true; }, function () { return false; });
    }
    var input = document.createElement('input');
    input.value = text;
    input.readOnly = true;
    input.className = 'fallback';
    anchor.after(input);
    input.focus();
    input.select();
    input.setSelectionRange(0, text.length);
    var ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    if (ok) input.remove();
    return Promise.resolve(ok);
  }

  function artworkUrl(slug) {
    return new URL('../api/v1/feeds/' + encodeURIComponent(slug) + '/artwork', location.href).href;
  }

  function cover(slug) {
    var img = document.createElement('img');
    img.className = 'cover';
    img.alt = '';
    img.width = 56;
    img.height = 56;
    img.loading = 'lazy';
    img.decoding = 'async';
    img.addEventListener('error', function () {
      var ph = document.createElement('span');
      ph.className = 'cover-ph';
      ph.setAttribute('aria-hidden', 'true');
      img.replaceWith(ph);
    });
    img.src = artworkUrl(slug);
    return img;
  }

  function manualFollow(base) {
    return isIos && /^https:\/\//i.test(base);
  }

  // Keep in step with subscribeLink() in frontend/src/utils/culvertLinks.ts.
  function subscribeHref(url) {
    if (/^https:\/\//i.test(url)) return 'pcast://' + url;
    return (isIos ? 'podcast://' : 'pcast://') + url.replace(/^http:\/\//i, '');
  }

  // Keep in step with addPageLink() in frontend/src/utils/culvertLinks.ts.
  function addPageHref(url) {
    try { return new URL(url).origin + '/add#' + url; } catch (e) { return null; }
  }

  function useAddPage(data, base) {
    return data.addPage === true && /^https:\/\//i.test(base);
  }

  function feedRow(feed, base, addPage) {
    var url = join(base, feed.path);
    var manual = !addPage && manualFollow(base);
    var item = document.createElement('li');
    item.className = 'feed';
    var title = document.createElement('p');
    title.className = 'feed-title';
    title.textContent = feed.title;
    title.title = feed.title;
    var head = document.createElement('div');
    head.className = 'feed-head';
    head.append(cover(feed.slug), title);
    var actions = document.createElement('div');
    actions.className = 'actions';
    var copy = document.createElement('button');
    copy.type = 'button';
    copy.className = manual ? 'btn btn-primary' : 'btn btn-secondary';
    copy.textContent = 'Copy';
    copy.addEventListener('click', function () {
      copyText(url, actions).then(function (ok) {
        copy.textContent = ok ? 'Copied' : 'Copy';
        if (ok) setTimeout(function () { copy.textContent = 'Copy'; }, 2000);
      });
    });
    var addHref = addPage ? addPageHref(url) : null;
    if (manual) {
      actions.append(copy);
    } else {
      var subscribe = document.createElement('a');
      subscribe.className = 'btn btn-primary';
      subscribe.textContent = 'Subscribe';
      subscribe.href = addHref || subscribeHref(url);
      actions.append(subscribe, copy);
    }
    item.append(head, actions);
    return item;
  }

  function show(data, useName) {
    var base = useName ? data.nameBase : data.ipBase;
    if (!data.feeds.length) {
      statusEl.textContent = 'No feeds yet. Add a podcast in MinusPod on your Mac first.';
      return;
    }
    statusEl.hidden = true;
    var addPage = useAddPage(data, base);
    if (!addPage && manualFollow(base)) {
      helpEl.textContent = 'Tap Copy. In Apple Podcasts, open Library, tap the menu (three dots), choose Follow a Show by URL and paste the address.';
    }
    helpEl.hidden = false;
    data.feeds.forEach(function (feed) { listEl.append(feedRow(feed, base, addPage)); });
  }

  function failed(err) {
    statusEl.textContent = err && err.message === 'expired'
      ? 'This code has expired. Open MinusPod on your Mac and choose Add to My Phone again.'
      : 'Could not load your feeds. Check that your phone is on the same network as your Mac, then reload.';
  }

  fetch(apiRoot, { cache: 'no-store' }).then(function (res) {
    if (res.status === 404) throw new Error('expired');
    if (!res.ok) throw new Error('failed');
    return res.json();
  }).then(function (data) {
    return nameReachable(data).then(function (useName) {
      show(data, useName);
      fetch(apiRoot + '/address', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ address: useName ? 'name' : 'ip' })
      }).catch(function () {});
    });
  }).catch(failed);
}());
