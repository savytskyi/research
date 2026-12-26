export async function fixturePage(browser, origin, options) {
  const page = await browser.newPage({ ...options, serviceWorkers: 'block' })
  await page.context().route('**/*', route =>
    new URL(route.request().url()).origin === origin ? route.continue() : route.abort())
  await page.context().routeWebSocket('**/*', socket => socket.close())
  return page
}
