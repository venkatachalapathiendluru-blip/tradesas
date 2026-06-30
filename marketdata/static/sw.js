const CACHE_NAME = 'strykex-v1';
const STATIC_ASSETS = [
  '/marketdata/daily-setup/',
  '/static/manifest.json',
];
const API_CACHE_TTL = 60 * 1000; // 1 minute for market data

self.addEventListener('install', function(e) {
  e.waitUntil(
    caches.open(CACHE_NAME).then(function(cache) {
      return cache.addAll(STATIC_ASSETS).catch(function() {});
    })
  );
  self.skipWaiting();
});

self.addEventListener('activate', function(e) {
  e.waitUntil(
    caches.keys().then(function(names) {
      return Promise.all(names.filter(function(n) { return n !== CACHE_NAME; }).map(function(n) { return caches.delete(n); }));
    })
  );
  self.clients.claim();
});

self.addEventListener('fetch', function(e) {
  var url = e.request.url;

  // Never cache: admin, autotrade order APIs, auth endpoints
  if (url.includes('/admin/') || url.includes('/api/multi-leg/') || url.includes('/api/webhook/') || url.includes('/auth/')) {
    return;
  }

  // Network-first for market data APIs (short TTL)
  if (url.includes('/api/') || url.includes('/marketdata/api/')) {
    e.respondWith(
      fetch(e.request).then(function(response) {
        if (response.ok) {
          var clone = response.clone();
          caches.open(CACHE_NAME).then(function(cache) {
            cache.put(e.request, clone);
          });
        }
        return response;
      }).catch(function() {
        return caches.match(e.request);
      })
    );
    return;
  }

  // Cache-first for static assets
  if (url.includes('/static/')) {
    e.respondWith(
      caches.match(e.request).then(function(cached) {
        return cached || fetch(e.request).then(function(response) {
          if (response.ok) {
            caches.open(CACHE_NAME).then(function(cache) { cache.put(e.request, response.clone()); });
          }
          return response;
        });
      })
    );
    return;
  }

  // Network-first for pages
  e.respondWith(
    fetch(e.request).catch(function() {
      return caches.match(e.request).then(function(cached) {
        return cached || caches.match('/marketdata/daily-setup/');
      });
    })
  );
});

// Push notifications for trade signals
self.addEventListener('push', function(e) {
  var data = e.data ? e.data.json() : {};
  var title = data.title || 'StrykeX Signal';
  var options = {
    body: data.body || 'New trade signal available',
    icon: '/static/marketdata/icons/icon-192.png',
    badge: '/static/marketdata/icons/icon-192.png',
    tag: 'trade-signal',
    data: { url: data.url || '/marketdata/daily-setup/' },
    actions: [
      { action: 'view', title: 'View Signal' },
      { action: 'dismiss', title: 'Dismiss' }
    ]
  };
  e.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', function(e) {
  e.notification.close();
  if (e.action === 'view' || !e.action) {
    var url = e.notification.data.url || '/marketdata/daily-setup/';
    e.waitUntil(clients.openWindow(url));
  }
});
