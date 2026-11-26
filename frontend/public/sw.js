/* Service worker that deliberately caches nothing.
 *
 * It exists for one reason: Chrome has historically required a fetch handler
 * before it will offer to install a web app, and an installed app is the
 * configuration most likely to keep recording when the phone puts the page
 * behind something else.
 *
 * Caching is the thing to avoid here. This app ships a hashed bundle and has
 * already cost several rounds of "the fix is not showing up" to stale copies;
 * a cache would make that permanent rather than a hard refresh away. So every
 * request goes to the network exactly as it would without a worker, and the
 * worker takes over immediately on update rather than waiting for every tab to
 * close.
 */
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));
// Registered, but deliberately answers nothing. Chrome's check is that a
// fetch handler exists; it does not have to respond. Calling respondWith here
// would put this worker in front of every request in the app, including the
// Range requests the audio player makes and the progress event stream - both
// of which browsers have historically handled badly through a worker. Leaving
// the event alone means the browser fetches exactly as it would without one.
self.addEventListener("fetch", () => {});
