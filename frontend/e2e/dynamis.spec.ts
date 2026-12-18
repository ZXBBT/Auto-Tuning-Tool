import { expect, test, type Page } from '@playwright/test'

// Require the isolated runner URL explicitly. Never default to a developer's live service.
const baseURL = process.env.DYNAMIS_E2E_URL
if (!baseURL) throw new Error('Set DYNAMIS_E2E_URL to an isolated test stack')
test.use({ baseURL })

function tile(page: Page, label: string) {
  return page.locator('.tile').filter({has: page.getByText(label, {exact: true})}).locator('.value')
}

test('loads a sample and switches to another pull', async ({page}) => {
  await page.goto('/')
  await expect(tile(page, 'WOT pull')).toContainText('rpm')
  await page.getByRole('button', {name: /Near the knock limit/}).click()
  await expect(page.locator('button.choice[aria-pressed=true]')).toContainText('Near the knock limit')
  await expect(page.locator('.findings')).toBeVisible()
  const octane = page.getByRole('slider', {name: 'Fuel octane (RON)'})
  for (const [key, value] of [['Home', 91], ['End', 104], ['Home', 91]] as const) {
    const pending = page.waitForResponse(r => r.url().includes(`/analysis?octane=${value}`))
    await octane.press(key)
    expect((await pending).status()).toBe(200)
    await expect(page.locator('.findings')).toBeVisible()
    await expect(page.getByRole('alert')).toHaveCount(0)
  }
})

test('retains a single event lost from a downsampled chart', async ({page}) => {
  await page.goto('/')
  const rows = Array.from({length: 1501}, (_, i) =>
    [i, 3000+i, i === 750 ? 20 : 10, 100, i === 750 ? 2 : 0].join(','))
  await page.locator('input[type=file]').setInputFiles({
    name: 'spike.csv', mimeType: 'text/csv',
    buffer: Buffer.from(['Time,RPM,Boost,Pedal,KR Cyl 1', ...rows].join('\n')),
  })
  await expect(tile(page, 'Peak boost')).toContainText('1.38')
  await expect(tile(page, 'Knock-retard samples')).toHaveText('1')
})

test('invalid uploads clear the previous result', async ({page}) => {
  await page.goto('/')
  await expect(tile(page, 'Peak boost')).toBeVisible()
  await page.locator('input[type=file]').setInputFiles({
    name: 'bad.csv', mimeType: 'text/csv', buffer: Buffer.from('Time,RPM,Boost\n0,bad,10'),
  })
  await expect(page.getByRole('alert')).toContainText('numeric')
  await expect(tile(page, 'Peak boost')).toHaveCount(0)
})

test('optimizer completes, exports the validated result and clears stale output on failure', async ({page}) => {
  await page.goto('/#optimizer')
  const run = page.getByRole('button', {name: 'Run optimizer'})
  await run.click()
  const download = page.getByRole('button', {name:'Download CSV'})
  await expect(download).toBeVisible({timeout: 20000})
  const pending = page.waitForEvent('download')
  await download.click()
  const file = await pending
  expect(file.suggestedFilename()).toBe('dynamis-tune.csv')
  const csv = await (await file.createReadStream()).toArray()
  const [header, ...rows] = Buffer.concat(csv).toString().trim().split('\n')
  const index = header.split(',').indexOf('effective_margin')
  expect(index).toBeGreaterThan(0)
  expect(rows).toHaveLength(10)
  for (const row of rows) expect(Number(row.split(',')[index])).toBeGreaterThanOrEqual(0.1)
  await page.route('**/api/optimize', route => route.fulfill({status: 429, json: {detail: 'queue full'}}))
  await run.click()
  await expect(page.getByRole('alert')).toContainText('queue full')
  await expect(download).toHaveCount(0)
})

test('explorer submits an endpoint value', async ({page}) => {
  await page.goto('/#explorer')
  await expect(tile(page,'Torque (surrogate)')).toContainText('Nm')
  const received = page.waitForResponse(r => r.url().endsWith('/api/predict') && r.request().postDataJSON().rpm === 7000)
  await page.getByRole('slider', {name: 'Engine speed'}).press('End')
  expect((await received).status()).toBe(200)
})

test('decodes frames, distinguishes CRC and counter faults, and reconnects', async ({page}) => {
  await page.goto('/#can')
  const connect = page.getByRole('button', {name:'Connect to ECU stream'})
  await connect.click()
  await expect(tile(page, 'Frames received')).not.toHaveText('0')
  await page.getByRole('button', {name: 'Inject bit flip'}).click()
  await expect(tile(page,'CRC errors')).toHaveText('1')
  await expect(tile(page,'Counter gaps')).toHaveText('0')
  await page.getByRole('button', {name:'Drop a frame'}).click()
  await expect(tile(page,'Counter gaps')).toHaveText('1')
  await page.getByRole('button', {name:'Disconnect'}).click()
  await connect.click()
  await expect(tile(page, 'Frames received')).not.toHaveText('0')
  await expect(tile(page,'CRC errors')).toHaveText('0')
  await expect(tile(page,'Counter gaps')).toHaveText('0')
})

test('mobile navigation and theme survive reload', async ({page}) => {
  await page.setViewportSize({width:390, height:844})
  await page.goto('/')
  await page.getByRole('button', {name:'Toggle light/dark theme'}).click()
  const theme = await page.locator('html').getAttribute('data-theme')
  expect(theme).toMatch(/dark|light/)
  await page.getByRole('tab', {name:'Optimizer'}).click()
  await page.reload()
  await expect(page.locator('html')).toHaveAttribute('data-theme', theme!)
  await expect(page.getByRole('button', {name:'Run optimizer'})).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})

test('API failure leaves navigation usable', async ({page}) => {
  await page.route('**/api/health', r => r.fulfill({status:503}))
  await page.goto('/')
  await expect(page.getByText('API unreachable')).toBeVisible()
  await page.getByRole('tab', {name:'How it works'}).click()
  await expect(page.getByRole('tab', {name:'How it works'})).toHaveAttribute('aria-selected', 'true')
})
