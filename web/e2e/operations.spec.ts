import { expect, test } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

const email = process.env.E2E_EMAIL
const password = process.env.E2E_PASSWORD
const pondName = process.env.E2E_POND_NAME ?? 'QA Blue Pond'
const secondOrg = process.env.E2E_SECOND_ORG_NAME
const secondOrgFarm = process.env.E2E_SECOND_ORG_FARM_NAME
const notificationTitle = process.env.E2E_NOTIFICATION_TITLE
const apiBase = process.env.E2E_API_URL

test.beforeEach(async ({ page }) => {
  test.skip(!email || !password, 'Set E2E_EMAIL and E2E_PASSWORD for an isolated test account.')
  await page.goto('/')
  await page.getByLabel('Email').fill(email!)
  await page.getByLabel('Password').fill(password!)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('heading', { name: 'Operations overview' })).toBeVisible()
  await expect(page.getByRole('status').filter({ hasText: 'API connected' })).toBeVisible()
})

test('navigation, pond workspace, and direct-link refresh', async ({ page }) => {
  await page.getByRole('button', { name: 'Farms & ponds' }).click()
  await page.getByRole('button', { name: new RegExp(pondName) }).first().click()
  await expect(page.getByRole('heading', { name: pondName })).toBeVisible()
  await expect(page.getByText(/Configured critical DO threshold:/)).toBeVisible()
  await page.reload()
  await expect(page.getByRole('heading', { name: pondName })).toBeVisible()
  await page.getByRole('button', { name: 'Back to overview' }).click()
  await expect(page).toHaveURL(/#overview$/)
})

test('farm and pond creation leads directly into the new pond workspace', async ({ page }) => {
  const farmName = `QA browser farm ${Date.now()}`
  const newPond = `QA browser pond ${Date.now()}`
  await page.getByRole('button', { name: 'Farms & ponds' }).click()
  await page.getByLabel('Farm name').fill(farmName)
  await page.getByRole('button', { name: 'Create farm' }).click()
  await expect(page.getByText('Farm created.')).toBeVisible()

  const pondForm = page.locator('form').filter({ has: page.getByRole('heading', { name: 'Create pond' }) })
  const farmOption = await pondForm.locator('select').first().locator('option').filter({ hasText: farmName }).getAttribute('value')
  expect(farmOption).toBeTruthy()
  await pondForm.locator('select').first().selectOption(farmOption!)
  await page.getByLabel('Pond name').fill(newPond)
  await page.getByLabel('Species').fill('carp')
  await pondForm.getByRole('button', { name: 'Create pond' }).click()
  await expect(page.getByText('Pond created.')).toBeVisible()
  await page.getByRole('button', { name: new RegExp(newPond) }).click()
  await expect(page.getByRole('heading', { name: newPond })).toBeVisible()
})

test('app pages pass axe checks and remain within responsive viewport bounds', async ({ page }) => {
  await expect(page.getByRole('heading', { name: 'Risk distribution' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Sensor health' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Forecast summaries' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Recommendations' })).toBeVisible()
  await expect(page.getByText('UNREAD NOTIFICATIONS')).toBeVisible()

  test.setTimeout(120_000)
  const views = [
    ['Overview', 'Operations overview'], ['Farms & ponds', 'Farms & ponds'], ['Analytics', 'Analytics'],
    ['Sensors & devices', 'Sensors & devices'], ['Alerts', 'Alert management'],
    ['Notifications', 'Notifications'], ['Settings', 'Settings'],
  ] as const
  const sizes = [[1440, 900], [1366, 768], [768, 1024], [390, 844], [360, 800], [320, 720]] as const
  for (const [width, height] of sizes) {
    await page.setViewportSize({ width, height })
    for (const [navigation, heading] of views) {
      await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('button', { name: navigation }).click()
      await expect(page.getByRole('heading', { name: heading })).toBeVisible()
      if (width === 1440) {
        const results = await new AxeBuilder({ page }).analyze()
        expect(results.violations.filter(x => x.impact === 'critical' || x.impact === 'serious'), `${navigation} accessibility findings`).toEqual([])
      }
      const { scrollWidth, clientWidth } = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
      }))
      expect(scrollWidth, `${navigation} horizontal overflow at ${width}x${height}`).toBeLessThanOrEqual(clientWidth)
    }
    await page.goto(`/#pond/${process.env.E2E_POND_ID ?? '1'}`)
    await expect(page.getByRole('heading', { name: pondName })).toBeVisible()
    if (width === 1440) {
      const results = await new AxeBuilder({ page }).analyze()
      expect(results.violations.filter(x => x.impact === 'critical' || x.impact === 'serious'), 'Pond Workspace accessibility findings').toEqual([])
    }
    const { scrollWidth, clientWidth } = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
    }))
    expect(scrollWidth, `Pond Workspace horizontal overflow at ${width}x${height}`).toBeLessThanOrEqual(clientWidth)
  }
})

test('settings report API health and load organization health configuration', async ({ page }) => {
  await page.getByRole('button', { name: 'Settings' }).click()
  await expect(page.getByRole('heading', { name: 'Account & access' })).toBeVisible()
  await expect(page.getByText('Available', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Save configuration' })).toBeVisible()
  await page.getByRole('button', { name: 'Save configuration' }).click()
  await expect(page.getByText('Sensor health configuration saved.')).toBeVisible()
})

test('gateway credentials are one-time and sensor channels register against that gateway', async ({ page }) => {
  const farmName = `QA device farm ${Date.now()}`
  const pondForGateway = `QA device pond ${Date.now()}`
  await page.getByRole('button', { name: 'Farms & ponds' }).click()
  await page.getByLabel('Farm name').fill(farmName)
  await page.getByRole('button', { name: 'Create farm' }).click()
  await expect(page.getByText('Farm created.')).toBeVisible()
  const pondForm = page.locator('form').filter({ has: page.getByRole('heading', { name: 'Create pond' }) })
  const farmOption = await pondForm.locator('select').first().locator('option').filter({ hasText: farmName }).getAttribute('value')
  expect(farmOption).toBeTruthy()
  await pondForm.locator('select').first().selectOption(farmOption!)
  await page.getByLabel('Pond name').fill(pondForGateway)
  await page.getByLabel('Species').fill('carp')
  await pondForm.getByRole('button', { name: 'Create pond' }).click()
  await expect(page.getByText('Pond created.')).toBeVisible()

  await page.getByRole('button', { name: 'Sensors & devices' }).click()
  const deviceName = `QA gateway ${Date.now()}`
  const serial = `QA-SERIAL-${Date.now()}`
  const deviceForm = page.locator('form').filter({ has: page.getByRole('heading', { name: 'Register gateway' }) })
  const pondOption = await deviceForm.locator('select').first().locator('option').filter({ hasText: pondForGateway }).first().getAttribute('value')
  expect(pondOption).toBeTruthy()
  await deviceForm.locator('select').first().selectOption(pondOption!)
  await page.getByLabel('Device name').fill(deviceName)
  await page.getByLabel('Serial number').fill(serial)
  await page.getByRole('button', { name: 'Register device' }).click()

  const credential = page.locator('[role="alert"] code')
  await expect(credential).toBeVisible()
  const oneTimeSecret = await credential.innerText()
  expect(oneTimeSecret.length).toBeGreaterThan(20)
  await page.getByRole('button', { name: 'Hide credential' }).click()
  expect(await page.locator('body').evaluate((el, secret) => el.textContent?.includes(secret) ?? false, oneTimeSecret)).toBe(false)

  const sensorForm = page.locator('form').filter({ has: page.getByRole('heading', { name: 'Register sensor channel' }) })
  const gatewayOption = sensorForm.locator('select').first().locator('option').filter({ hasText: deviceName })
  await expect(gatewayOption).toHaveCount(1)
  await sensorForm.locator('select').first().selectOption(await gatewayOption.getAttribute('value') ?? '')
  await page.getByLabel('Sensor serial').fill(`QA-SENSOR-${Date.now()}`)
  await page.getByRole('button', { name: 'Register channel' }).click()
  await expect(page.getByText('Sensor channel registered.')).toBeVisible()

  const deviceCard = page.locator('.panel')
    .filter({ hasText: deviceName })
    .filter({ has: page.getByRole('button', { name: 'Device details' }) })
    .last()
  await deviceCard.getByRole('button', { name: 'Device details' }).click()
  await expect(deviceCard.getByRole('heading', { name: 'Credentials' })).toBeVisible()
  expect(await page.locator('body').evaluate((el, secret) => el.textContent?.includes(secret) ?? false, oneTimeSecret)).toBe(false)
})

test('organization switching reloads the farm and pond scope', async ({ page }) => {
  test.skip(!secondOrg || !secondOrgFarm, 'Set secondary organization and farm names in the isolated test database.')
  const organizationSelect = page.getByLabel('Active organization')
  const organizationId = await organizationSelect.locator('option').filter({ hasText: secondOrg! }).getAttribute('value')
  expect(organizationId).toBeTruthy()
  await organizationSelect.selectOption(organizationId!)
  await page.getByRole('button', { name: 'Farms & ponds' }).click()
  await expect(page.locator('.row').filter({ hasText: secondOrgFarm! }).first()).toBeVisible()
  await expect(page.locator('.row').filter({ hasText: 'QA Browser Farm' })).toHaveCount(0)
})

test('operator role does not see administrator-only management actions', async ({ page }) => {
  test.skip(!apiBase, 'Set E2E_API_URL to the isolated backend base URL for role setup.')
  const login = await page.request.post(`${apiBase}/auth/login`, { form: { username: email!, password: password! } })
  expect(login.ok(), `isolated admin login returned ${login.status()}`).toBeTruthy()
  const adminSession = await login.json() as { access_token: string; active_organization: { id: number } }
  const operatorEmail = `qa-operator-${Date.now()}@example.test`
  const operatorPassword = `Isolated-Operator-${Date.now()}!`
  const createOperator = await page.request.post(`${apiBase}/organizations/${adminSession.active_organization.id}/members`, {
    headers: { Authorization: `Bearer ${adminSession.access_token}` },
    data: { email: operatorEmail, password: operatorPassword, role: 'operator' },
  })
  expect(createOperator.status()).toBe(201)

  await page.locator('.profile').getByRole('button', { name: 'Sign out' }).click()
  await page.getByLabel('Email').fill(operatorEmail)
  await page.getByLabel('Password').fill(operatorPassword)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('heading', { name: 'Operations overview' })).toBeVisible()
  await page.getByRole('button', { name: 'Farms & ponds' }).click()
  await expect(page.getByRole('heading', { name: 'Create farm' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Sensors & devices' }).click()
  await expect(page.getByRole('button', { name: 'Register device' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Register channel' })).toHaveCount(0)
})

test('alert acknowledgement and false-alarm feedback persist after reload', async ({ page }) => {
  const marker = process.env.E2E_ALERT_MARKER
  test.skip(!marker, 'Seed a non-critical warning alert in the isolated test database.')
  await page.getByRole('button', { name: 'Alerts' }).click()
  const card = page.locator('article.panel').filter({ hasText: marker! })
  await expect(card).toBeVisible()
  await card.getByRole('button', { name: 'Acknowledge' }).click()
  await expect(card.getByText('acknowledged', { exact: true })).toBeVisible()
  await card.getByRole('button', { name: 'Mark false alarm' }).click()
  await expect(card.getByText('false_alarm', { exact: true })).toBeVisible()
  await card.getByRole('button', { name: 'Alert history' }).click()
  await expect(card.getByRole('heading', { name: 'Timeline' })).toBeVisible()
  await expect(card.getByText('false_alarm', { exact: true }).last()).toBeVisible()
  await expect(card.getByText('No delivery records available.')).toBeVisible()
  await page.reload()
  await page.getByRole('button', { name: 'Alerts' }).click()
  await expect(page.locator('article.panel').filter({ hasText: marker! }).getByText('false_alarm', { exact: true })).toBeVisible()
})

test('notification inbox marks a test message read and preserves that state', async ({ page }) => {
  test.skip(!notificationTitle, 'Seed a test in-app notification in the isolated test database.')
  await page.getByRole('button', { name: 'Notifications' }).click()
  const row = page.locator('.row').filter({ hasText: notificationTitle! })
  await expect(row.getByText(/^Unread/)).toBeVisible()
  await row.getByRole('button', { name: 'Mark read' }).click()
  await expect(row.getByText(/^Read/)).toBeVisible()
  await page.reload()
  await page.getByRole('button', { name: 'Notifications' }).click()
  await expect(page.locator('.row').filter({ hasText: notificationTitle! }).getByText(/^Read/)).toBeVisible()
  const policyName = `QA policy ${Date.now()}`
  const policyForm = page.locator('form').filter({ has: page.getByRole('heading', { name: 'Create notification policy draft' }) })
  await policyForm.getByLabel('Name').fill(policyName)
  await policyForm.getByRole('button', { name: 'Create draft' }).click()
  await expect(policyForm.getByText('Draft policy created.', { exact: false })).toBeVisible()
  const activate = page.getByRole('button', { name: 'Activate' }).last()
  await expect(activate).toBeVisible()
  await activate.click()
  await expect(page.getByText('Saved successfully.')).toBeVisible()
  await expect(page.getByText('active', { exact: true }).last()).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Notification delivery worker' })).toBeVisible()
})

test('keyboard users can navigate the sidebar and sign out', async ({ page }) => {
  await page.keyboard.press('Tab')
  await expect(page.getByRole('button', { name: 'Overview' })).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(page.getByRole('button', { name: 'Farms & ponds' })).toBeFocused()
  for (let i = 0; i < 6; i++) await page.keyboard.press('Tab')
  await expect(page.locator('.profile').getByRole('button', { name: 'Sign out' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('heading', { name: 'Operations console' })).toBeVisible()
})
