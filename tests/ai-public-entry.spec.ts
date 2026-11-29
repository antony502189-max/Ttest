import { expect, test, type Page } from '@playwright/test'

async function recordDraft(page: Page) {
  await page.getByRole('button', { name: 'Grabar búsqueda', exact: true }).click()
  await expect(page.getByText('Grabando…', { exact: true })).toBeVisible()
  await page.waitForTimeout(300)
  await page.getByRole('button', { name: 'Terminar grabación', exact: true }).click()
  await expect(page.locator('#ai-search-text')).toHaveValue('пример голосового запроса')
}

for (const width of [390, 1440]) for (const ready of [true, false]) {
  test(`public home ${width}px ready=${ready}: bounded guest API and unchanged manual controls`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 })
    await page.addInitScript(() => {
      localStorage.setItem('112233:language:v1', 'es')
      localStorage.setItem('112233:mobile-onboarding:v1', 'done')
    })
    const sid = '00000000-0000-4000-8000-000000000001'
    const ref = '00000000-0000-4000-8000-000000000002'
    let calls = 0, version = 0, transcriptions = 0
    const intent = () => ({ schema_version: 'ai-search.v1', taxonomy_version: 'rental.v1', session_id: sid, version,
      criteria: { rental_mode: { strength: 'hard', value: 'long' }, ...(version ? {budget:{strength:'hard',value:{amount:'600',currency:'EUR',period:'monthly'}}} : {}) } })
    const paths: string[] = []
    await page.route('**/*', route => {
      const request = route.request(), url = new URL(request.url()), path = url.pathname
      if (url.hostname !== '127.0.0.1') return route.abort()
      if (path.startsWith('/api/v1/ai-search/')) throw Error('AI escaped its isolated guest route')
      if (path.startsWith('/ai-pilot/api/v1/')) {
        paths.push(path)
        expect(request.headers().authorization).toBeUndefined()
        let value: unknown
        if (path.endsWith('/private-demo/status')) value = {attempts:calls,maximum:50,approved:true,halted:false,exhausted:false,catalog_ready:ready}
        else if (path.endsWith('/capabilities')) value = {text:true,map:true,voice:true,saved_searches:false}
        else if (path.endsWith('/identity')) value = {ready:true}
        else if (path.endsWith('/quota')) value = {remaining:3-calls}
        else if (path.endsWith('/voice')) {
          expect(ready).toBe(true)
          const body = request.postDataJSON()
          expect(Object.keys(body).sort()).toEqual(['audio_base64', 'media_type', 'transcribe_only'])
          expect(body.transcribe_only).toBe(true)
          expect(body.media_type).toBe('audio/wav')
          expect(Buffer.from(body.audio_base64, 'base64').subarray(0, 4).toString()).toBe('RIFF')
          transcriptions++
          value = { transcript: 'пример голосового запроса' }
        } else if (path.endsWith('/sessions')) {
          expect(request.postDataJSON().rental_mode).toBe('long')
          value = {intent:intent(),expires_at:'2099-01-01T00:00:00Z'}
        } else if (path.endsWith('/query')) {
          expect(ready).toBe(true)
          expect(request.postDataJSON().text).toBe('до 600 евро в месяц')
          calls++; version++
          value = {operation:{status:'succeeded',remaining:2,receipt:{result_ref:ref,count:0}},cards:{cards:{items:[],total:0,nextCursor:null,previousCursor:null},intent_hash:'public-hash'}}
        } else if (path.endsWith('/sessions/'+sid)) value = {intent:intent(),expires_at:'2099-01-01T00:00:00Z'}
        else if (path.endsWith('/results/'+ref)) value = {result_ref:ref,count:0,intent_hash:'public-hash',intent:intent()}
        else if (path.endsWith('/cards')) value = {cards:{items:[],total:0,nextCursor:null,previousCursor:null},intent_hash:'public-hash'}
        else throw Error('Unexpected public AI request: '+path)
        return route.fulfill({json:value})
      }
      if (path.startsWith('/api/')) return route.fulfill({status:404,json:{detail:'Not found'}})
      return route.continue()
    })
    await page.goto('/#/')
    const manual = page.getByRole('button', {name:width === 390 ? 'Buscar' : 'Ver habitaciones',exact:true})
    await expect(manual).toBeVisible()
    const voice = page.getByRole('button', {name:'Buscar con mi voz',exact:true})
    await expect(voice).toBeVisible()
    const siteLime = await voice.evaluate(node => {
      const sample = document.createElement('span')
      sample.style.color = 'var(--market-lime)'
      node.append(sample)
      const color = getComputedStyle(sample).color
      sample.remove()
      return color
    })
    await expect(voice).toHaveCSS('background-color', siteLime)
    await page.screenshot({path:`output/ai-home-public-${width}-${ready}.png`,fullPage:true})
    await voice.click()
    await expect(page.getByRole('button',{name:'Dictar búsqueda',exact:true})).toHaveCount(0)
    const findHousing = page.getByRole('button',{name:'Grabar búsqueda',exact:true})
    if (ready) await expect(findHousing).toBeEnabled()
    else await expect(findHousing).toBeDisabled()
    const draft = page.locator('#ai-search-text')
    const submit = page.getByRole('dialog').getByRole('button', { name: 'Buscar', exact: true })
    await expect(draft).toHaveCount(0)
    await expect(submit).toHaveCount(0)
    if (ready) {
      await recordDraft(page)
      expect(transcriptions).toBe(1)
      expect(calls).toBe(0)
      expect(paths).not.toContain('/ai-pilot/api/v1/ai-search/sessions')
      await draft.fill('до 600 евро в месяц')
      await expect(submit).toBeEnabled()
      await submit.click()
      await expect(page.getByText('600 EUR / mes',{exact:true}).first()).toBeVisible()
      expect(calls).toBe(1)
      await page.reload()
      await page.getByRole('button',{name:'Buscar con mi voz',exact:true}).click()
      await expect(page.getByText('600 EUR / mes',{exact:true}).first()).toBeVisible()
      expect(calls).toBe(1)
    } else expect(transcriptions).toBe(0)
    expect(paths).toContain('/ai-pilot/api/v1/private-demo/status')
  })
}

test('leaving the site clears the guest dialogue and replaces its session only on a new search', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 900 })
  await page.addInitScript(() => {
    localStorage.setItem('112233:language:v1', 'es')
    localStorage.setItem('112233:mobile-onboarding:v1', 'done')
  })
  const prefix = '/ai-pilot/api/v1/ai-search'
  const sessions = new Map<string, { version: number; budget?: string }>()
  const results = new Map<string, ReturnType<typeof intent>>()
  const requests: string[] = []
  const searched: { id: string; version: number }[] = []
  let nextId = 0
  const fakeId = () => `00000000-0000-4000-8000-${String(++nextId).padStart(12, '0')}`
  function intent(id: string, current: { version: number; budget?: string }) {
    return { schema_version: 'ai-search.v1', taxonomy_version: 'rental.v1', session_id: id, version: current.version,
      criteria: { rental_mode: { strength: 'hard', value: 'long' }, ...(current.budget ? {
        budget: { strength: 'hard', value: { amount: current.budget, currency: 'EUR', period: 'monthly' } },
      } : {}) } }
  }
  const session = (id: string) => ({ intent: intent(id, sessions.get(id)!), expires_at: '2099-01-01T00:00:00Z' })
  const pageOfCards = (ref: string) => ({ cards: { items: [], total: 0, nextCursor: null, previousCursor: null }, intent_hash: ref })

  await page.route('**/*', route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname
    if (url.hostname !== '127.0.0.1') return route.abort()
    if (path === '/ai-pilot/api/v1/private-demo/status') return route.fulfill({ json: {
      attempts: 30, maximum: 50, approved: false, halted: true, exhausted: false, catalog_ready: true, local_housing_available: true,
    } })
    if (!path.startsWith(`${prefix}/`)) {
      return path.startsWith('/api/') ? route.fulfill({ status: 404, json: {} }) : route.continue()
    }
    const [resource, id, action] = path.slice(prefix.length + 1).split('/')
    let value: unknown
    if (resource === 'capabilities') value = { text: true, map: true, voice: true, saved_searches: false, session_recovery: true }
    else if (resource === 'quota') value = { remaining: 3 }
    else if (resource === 'voice') value = { transcript: 'пример голосового запроса' }
    else if (resource === 'identity') value = { ready: true }
    else if (resource === 'sessions' && !id) {
      expect(request.method()).toBe('POST')
      expect(request.postDataJSON()).toMatchObject({ rental_mode: 'long' })
      requests.push('create')
      if (sessions.size === 3) return route.fulfill({ status: 429, json: { detail: 'SESSION_LIMIT' } })
      const newId = fakeId()
      sessions.set(newId, { version: 0 })
      value = session(newId)
    } else if (resource === 'sessions' && action === 'reset') {
      expect(request.method()).toBe('POST')
      expect(sessions.has(id)).toBe(true)
      expect(request.postDataJSON()).toMatchObject({ expected_version: sessions.get(id)!.version, rental_mode: 'long' })
      requests.push(`reset ${id}`)
      sessions.delete(id)
      const newId = fakeId()
      sessions.set(newId, { version: 0 })
      value = session(newId)
    } else if (resource === 'sessions' && !action) {
      expect(request.method()).toBe('GET')
      requests.push(`session ${id}`)
      if (!sessions.has(id)) return route.fulfill({ status: 404, json: { detail: 'SESSION_NOT_FOUND' } })
      value = session(id)
    } else if (resource === 'query') {
      const { session_id, expected_version, text } = request.postDataJSON()
      const current = sessions.get(session_id)
      expect(current?.version).toBe(expected_version)
      const budget = /^hasta (\d+) euros$/.exec(text)?.[1]
      expect(budget).toBeDefined()
      searched.push({ id: session_id, version: expected_version })
      requests.push(`query ${session_id}`)
      const next = { version: expected_version + 1, budget }
      const ref = fakeId()
      sessions.set(session_id, next)
      results.set(ref, intent(session_id, next))
      value = { operation: { status: 'succeeded', remaining: 2, receipt: { result_ref: ref, count: 0 } }, cards: pageOfCards(ref) }
    } else if (resource === 'results' && results.has(id)) {
      requests.push(`result ${id}${action ? ` ${action}` : ''}`)
      value = action === 'cards' ? pageOfCards(id) : { result_ref: id, count: 0, intent_hash: id, intent: results.get(id) }
    } else throw Error(`Unexpected AI request: ${path}`)
    return route.fulfill({ json: value })
  })

  const entry = page.getByRole('button', { name: 'Buscar con mi voz', exact: true })
  const dialog = page.getByRole('dialog')
  const draft = dialog.locator('#ai-search-text')
  const committed = dialog.getByRole('region', { name: 'Resultados confirmados' })
  const mode = dialog.locator('#ai-rental-mode')
  async function search(amount: number) {
    await draft.fill(`hasta ${amount} euros`)
    await dialog.getByRole('button', { name: 'Buscar', exact: true }).click()
    await expect(committed.getByText(`${amount} EUR / mes`, { exact: true }).first()).toBeVisible()
    await expect(mode).toBeEnabled()
  }

  await page.goto('/#/')
  await entry.click()
  await recordDraft(page)
  await search(600)

  await page.reload()
  await entry.click()
  await expect(committed.getByText('600 EUR / mes', { exact: true }).first()).toBeVisible()
  await expect(mode).toHaveValue('keep')
  await recordDraft(page)
  await search(610)
  expect(searched).toEqual([{ id: searched[0].id, version: 0 }, { id: searched[0].id, version: 1 }])

  await recordDraft(page)
  await draft.fill('borrador sin enviar')
  for (const amount of [620, 630, 640, 650]) {
    const previous = searched.at(-1)!.id
    const boundary = requests.length
    await page.goto('about:blank')
    await page.goBack()
    expect(await page.evaluate(() => (performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming).type))
      .toBe('back_forward')
    await entry.click()
    await expect(committed).toHaveCount(0)
    await expect(draft).toHaveCount(0)
    await expect(mode).toHaveValue('long')
    await recordDraft(page)
    expect(requests.slice(boundary)).toEqual([])

    await search(amount)
    const current = searched.at(-1)!
    expect(current.version).toBe(0)
    expect(current.id).not.toBe(previous)
    expect(requests.slice(boundary, boundary + 3)).toEqual([`session ${previous}`, `reset ${previous}`, `query ${current.id}`])
  }
  expect(sessions.size).toBe(1)
  expect(requests.filter(request => request === 'create')).toHaveLength(1)
})

for (const width of [390, 1440]) {
  test(`registered explicit save ${width}px retries without another model call or persisted token`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 })
    await page.addInitScript(() => {
      const id = '00000000-0000-4000-8000-000000000011'
      localStorage.setItem('112233:language:v1', 'es')
      localStorage.setItem('112233:mobile-onboarding:v1', 'done')
      localStorage.setItem('112233:session:v1', JSON.stringify(id))
      localStorage.setItem('112233:users:v1', JSON.stringify([{ id, name: 'Synthetic', email: 'synthetic@example.test',
        password: '', passwordHash: 'offline', role: 'tenant', initials: 'S', phone: '', whatsapp: '', telegram: '', about: '',
        showPhone: false, showWhatsApp: false, emailVerified: true }]))
    })
    const sid = '00000000-0000-4000-8000-000000000001', ref = '00000000-0000-4000-8000-000000000002'
    let calls = 0, saves = 0, issues = 0
    const intent = () => ({ schema_version: 'ai-search.v1', taxonomy_version: 'rental.v1', session_id: sid, version: calls,
      criteria: { rental_mode: { strength: 'hard', value: 'long' }, ...(calls ? { furnished: { strength: 'hard', value: false } } : {}) } })
    await page.route('**/*', route => {
      const request = route.request(), url = new URL(request.url()), path = url.pathname
      if (url.hostname !== '127.0.0.1') return route.abort()
      if (path === '/api/v1/saved-searches/ai/capabilities') return route.fulfill({ json: { save: true } })
      if (path === '/api/v1/saved-searches/ai' && request.method() === 'POST') {
        expect(request.headers().authorization).toBe('Bearer synthetic-primary-token')
        expect(request.postDataJSON()).toEqual({ token: 'synthetic-signed-handoff' })
        saves++
        return route.fulfill({ status: saves === 1 ? 503 : 200, json: saves === 1 ? { detail: 'unavailable' } : { id: ref, matcher: 'ai.v1', enabled: true, revision: 1, name: '' } })
      }
      if (path.startsWith('/ai-pilot/api/v1/')) {
        expect(request.headers().authorization).toBeUndefined()
        let value: unknown
        if (path.endsWith('/private-demo/status')) value = { attempts: calls, maximum: 50, approved: true, halted: false, exhausted: false, catalog_ready: true }
        else if (path.endsWith('/capabilities')) value = { text: true, map: true, voice: true, saved_searches: false, save_handoff: true }
        else if (path.endsWith('/identity')) value = { ready: true }
        else if (path.endsWith('/quota')) value = { remaining: 3 - calls }
        else if (path.endsWith('/voice')) value = { transcript: 'пример голосового запроса' }
        else if (path.endsWith('/sessions')) value = { intent: intent(), expires_at: '2099-01-01T00:00:00Z' }
        else if (path.endsWith('/sessions/' + sid)) value = { intent: intent(), expires_at: '2099-01-01T00:00:00Z' }
        else if (path.endsWith('/query')) { calls++; value = { operation: { status: 'succeeded', remaining: 2, receipt: { result_ref: ref, count: 0 } }, cards: { cards: { items: [], total: 0, nextCursor: null, previousCursor: null }, intent_hash: 'frozen-hash' } } }
        else if (path.endsWith('/results/' + ref)) value = { result_ref: ref, count: 0, intent_hash: 'frozen-hash', intent: intent() }
        else if (path.endsWith('/results/' + ref + '/save-token')) { issues++; value = { token: 'synthetic-signed-handoff', expires_in: 300 } }
        else throw Error('Unexpected guest route: ' + path)
        return route.fulfill({ json: value })
      }
      if (path.startsWith('/api/')) return route.fulfill({ status: 404, json: {} })
      return route.continue()
    })
    await page.goto('/#/')
    await page.evaluate(async () => { const client = await import('/src/api/client.ts'); client.setAccessToken('synthetic-primary-token') })
    await page.getByRole('button', { name: 'Buscar con mi voz', exact: true }).click()
    await recordDraft(page)
    await page.locator('#ai-search-text').fill('sin muebles')
    await page.getByRole('dialog').getByRole('button', { name: 'Buscar', exact: true }).click()
    const save = page.getByRole('button', { name: 'Guardar búsqueda y activar avisos', exact: true })
    await expect(save).toBeVisible()
    await save.click()
    await expect(page.getByText(/No se pudo guardar\. Comprueba/)).toBeVisible()
    await save.click()
    await expect(page.getByText(/Búsqueda guardada\. Puedes pausar/)).toBeVisible()
    expect({ calls, saves, issues }).toEqual({ calls: 1, saves: 2, issues: 2 })
    expect(await page.evaluate(() => JSON.stringify({ ...localStorage, ...sessionStorage }))).not.toContain('synthetic-signed-handoff')
  })
}

for (const width of [390, 1440]) for (const flow of ["register", "login", "login-then-register"]) test(`${flow} returns to the owned AI result ${width}px without another search or automatic save`, async ({ page }) => {
  await page.setViewportSize({width,height:1000})
  const sid='00000000-0000-4000-8000-000000000081',ref='00000000-0000-4000-8000-000000000082'
  await page.addInitScript(({sid,ref})=>{
    localStorage.setItem('112233:language:v1','es');localStorage.setItem('112233:mobile-onboarding:v1','done')
    sessionStorage.setItem('112233:ai-continuation:v1:public-guest',JSON.stringify({sessionId:sid,resultRef:ref}))
  },{sid,ref})
  const intent={schema_version:'ai-search.v1',taxonomy_version:'rental.v1',session_id:sid,version:1,
    criteria:{rental_mode:{strength:'hard',value:'long'},budget:{strength:'hard',value:{amount:'700',currency:'EUR',period:'monthly'}},furnished:{strength:'hard',value:true}}}
  let searches=0,saves=0,tokens=0
  await page.route('**/*',route=>{
    const r=route.request(),url=new URL(r.url()),p=url.pathname
    if(url.hostname!=='127.0.0.1')return route.abort()
    if(p==='/api/v1/saved-searches/ai/capabilities')return route.fulfill({json:{save:true}})
    if(p==='/api/v1/saved-searches/ai'&&r.method()==='POST'){
      saves++;expect(r.headers().authorization).toBe('Bearer synthetic-primary-token')
      return route.fulfill({json:{id:ref,matcher:'ai.v1',enabled:true,revision:1,name:''}})
    }
    if(p.startsWith('/ai-pilot/api/v1/')){
      expect(r.headers().authorization).toBeUndefined()
      if(p.endsWith('/query')||p.endsWith('/voice')){searches++;throw Error('Registration must not search again')}
      let value:unknown
      if(p.endsWith('/private-demo/status'))value={attempts:30,maximum:50,approved:false,halted:true,catalog_ready:true,local_housing_available:true}
      else if(p.endsWith('/capabilities'))value={text:true,map:true,voice:true,saved_searches:false,save_handoff:true}
      else if(p.endsWith('/quota'))value={remaining:0}
      else if(p.endsWith('/sessions/'+sid))value={intent,expires_at:'2099-01-01T00:00:00Z'}
      else if(p.endsWith('/results/'+ref))value={result_ref:ref,count:0,intent_hash:'registration-owned',intent}
      else if(p.endsWith('/cards'))value={cards:{items:[],total:0,nextCursor:null,previousCursor:null},intent_hash:'registration-owned'}
      else if(p.endsWith('/save-token')){tokens++;value={token:'synthetic-signed-handoff',expires_in:300}}
      else throw Error('Unexpected request '+p)
      return route.fulfill({json:value})
    }
    if(p.startsWith('/api/'))return route.fulfill({status:404,json:{}})
    return route.continue()
  })
  await page.goto('/#/')
  await page.getByRole('button',{name:'Buscar con mi voz',exact:true}).click()
  await page.getByRole('link',{name:'Regístrate para guardar esta búsqueda',exact:true}).click()
  if (flow !== 'register') {
    await page.getByRole('link',{name:'Accede',exact:true}).click()
    if (flow === 'login') await page.getByRole('button',{name:'Continuar con Google',exact:false}).click()
    else {
      await page.getByRole('button',{name:'Iniciar sesión con email',exact:true}).click()
      await page.getByRole('link',{name:'Crear una cuenta',exact:true}).click()
    }
  }
  if (flow !== 'login') {
    await page.locator('#register-name').fill('Synthetic Registration')
    await page.locator('#register-email').fill(`registration-${width}@example.test`)
    await page.locator('#register-password').fill('Synthetic-password-2026!')
    await page.locator('#register-confirm').fill('Synthetic-password-2026!')
    await page.getByRole('checkbox').check()
    await page.getByRole('button',{name:'Crear cuenta',exact:true}).click()
    await page.getByRole('link',{name:'Volver a mi búsqueda',exact:true}).click()
  }
  await expect(page.getByRole('dialog')).toBeVisible()
  await expect(page.getByText('700 EUR / mes',{exact:true}).first()).toBeVisible()
  const save=page.getByRole('button',{name:'Guardar búsqueda y activar avisos',exact:true})
  await expect(save).toBeEnabled();expect({searches,saves,tokens}).toEqual({searches:0,saves:0,tokens:0})
  await page.evaluate(async()=>{const client=await import('/src/api/client.ts');client.setAccessToken('synthetic-primary-token')})
  await save.click();await expect(page.getByText(/Búsqueda guardada\. Puedes pausar/)).toBeVisible()
  expect({searches,saves,tokens}).toEqual({searches:0,saves:1,tokens:1})
  const stored=await page.evaluate(()=>JSON.stringify({...localStorage,...sessionStorage}))
  expect(stored).not.toContain('synthetic-signed-handoff')
})

test('ordinary registration still leads to the profile', async ({page})=>{
  await page.addInitScript(()=>{localStorage.setItem('112233:language:v1','es');localStorage.setItem('112233:mobile-onboarding:v1','done')})
  await page.route('**/*',r=>new URL(r.request().url()).hostname!=='127.0.0.1'?r.abort():r.continue())
  await page.goto('/#/registro')
  await page.locator('#register-name').fill('Ordinary Synthetic')
  await page.locator('#register-email').fill('ordinary-registration@example.test')
  await page.locator('#register-password').fill('Synthetic-password-2026!')
  await page.locator('#register-confirm').fill('Synthetic-password-2026!')
  await page.getByRole('checkbox').check();await page.getByRole('button',{name:'Crear cuenta',exact:true}).click()
  await expect(page.getByRole('link',{name:'Abrir mi perfil',exact:true})).toHaveAttribute('href','#/perfil')
  await expect(page.getByRole('link',{name:'Volver a mi búsqueda',exact:true})).toHaveCount(0)
})

for(const pending of [false,true]) test(`catalog status recovers automatically without dispatch; pending=${pending}`,async({page})=>{
  await page.clock.install()
  await page.addInitScript(()=>{localStorage.setItem('112233:language:v1','es');localStorage.setItem('112233:mobile-onboarding:v1','done')})
  let ready=pending,statusReads=0
  const keys:string[]=[]
  const sid='00000000-0000-4000-8000-000000000091'
  const session={intent:{schema_version:'ai-search.v1',taxonomy_version:'rental.v1',session_id:sid,version:0,criteria:{rental_mode:{strength:'hard',value:'long'}}},expires_at:'2099-01-01T00:00:00Z'}
  await page.route('**/*',route=>{
    const r=route.request(),u=new URL(r.url()),p=u.pathname
    if(u.hostname!=='127.0.0.1')return route.abort()
    if(p.startsWith('/ai-pilot/api/')){
      let value:unknown
      if(p.endsWith('/private-demo/status')){statusReads++;value={attempts:30,maximum:50,approved:false,halted:true,exhausted:false,catalog_ready:ready,local_housing_available:ready}}
      else if(p.endsWith('/capabilities'))value={text:true,map:true,voice:true,saved_searches:false}
      else if(p.endsWith('/quota'))value={remaining:3}
      else if(p.endsWith('/identity'))value={ready:true}
      else if(p.endsWith('/voice'))value={transcript:'пример голосового запроса'}
      else if(p.endsWith('/sessions')||p.endsWith('/sessions/'+sid))value=session
      else if(p.endsWith('/query')){
        keys.push(r.postDataJSON().idempotency_key)
        if(keys.length===1){ready=false;return route.fulfill({status:503,json:{detail:'SOURCE_COVERAGE_UNAVAILABLE'}})}
        value={operation:{status:'failed',remaining:3,failure_code:'INTENT_CLARIFICATION_REQUIRED',receipt:null},cards:null}
      }else throw Error('Unexpected recovery route '+p)
      return route.fulfill({json:value})
    }
    if(p.startsWith('/api/'))return route.fulfill({status:404,json:{}})
    return route.continue()
  })
  await page.goto('/#/');await page.getByRole('button',{name:'Buscar con mi voz',exact:true}).click()
  if(pending){await recordDraft(page); await page.locator('#ai-search-text').fill('до 600 евро в месяц'); await page.getByRole('dialog').getByRole('button', { name: 'Buscar', exact: true }).click();await expect(page.getByRole('button',{name:'Comprobar el mismo intento',exact:true})).toBeEnabled()}
  await expect(page.locator('[data-private-demo-status]')).toContainText(/actualiza|actualizando/)
  const stored=await page.evaluate(()=>sessionStorage.getItem('112233:ai-continuation:v1:public-guest'))
  const before=statusReads;ready=true;await page.clock.fastForward(5100)
  await expect(page.locator('[data-private-demo-status]')).toContainText('Busca por voz o texto')
  expect(statusReads).toBeGreaterThan(before);expect(keys.length).toBe(pending?1:0)
  expect(await page.evaluate(()=>sessionStorage.getItem('112233:ai-continuation:v1:public-guest'))).toBe(stored)
  if(pending){
    await page.getByRole('button',{name:'Comprobar el mismo intento',exact:true}).click()
    await expect.poll(() => keys.length).toBe(2)
    expect(keys[0]).toBe(keys[1])
  }
  if (pending) await expect(page.getByRole('dialog').getByRole('button', { name: 'Buscar', exact: true })).toBeEnabled()
  else await expect(page.locator('#ai-search-text')).toHaveCount(0)
  await expect(page.getByRole('button',{name:pending ? 'Volver a grabar' : 'Grabar búsqueda',exact:true})).toBeEnabled()
  ready=false;await page.evaluate(()=>window.dispatchEvent(new Event('focus')))
  await expect(page.locator('[data-private-demo-status]')).toContainText('actualizando')
  await page.getByRole('button',{name:'Cerrar',exact:true}).click()
  // Radix retains the closing dialog until its exit animation finishes. With
  // the fake clock installed, finish that animation before testing unmount.
  await page.clock.runFor(500)
  await expect(page.locator('[data-private-demo-status]')).toHaveCount(0)
  const afterClose=statusReads;await page.clock.fastForward(15000);expect(statusReads).toBe(afterClose)
})
