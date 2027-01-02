const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const { spawn } = require('node:child_process');
const BASE = 'http://127.0.0.1:8765';
let server, browser;
before(async () => {
  server = spawn('python', ['-m','http.server','8765','--bind','127.0.0.1'], {stdio:'ignore'});
  let ready=false;
  for(let i=0;i<40;i++){try{if((await fetch(BASE)).ok){ready=true;break}}catch{} await new Promise(r=>setTimeout(r,250))}
  assert.ok(ready,'local server failed to start');
  browser=await chromium.launch({headless:true});
});
after(async()=>{if(browser)await browser.close();if(server)server.kill()});
async function app(){const page=await browser.newPage();const errors=[];page.on('pageerror',e=>errors.push(e.message));await page.goto(BASE);await page.waitForFunction(()=>!document.querySelector('#count')?.textContent.includes('Loading'));return {page,errors}}
test('feed and event cards render with readable or explicitly unknown times',async()=>{const {page,errors}=await app();assert.ok(await page.locator('#eventlist .event').count()>0);const t=await page.locator('#eventlist .event').first().locator('p').first().innerText();assert.ok(t.includes('Time not listed')||/\b\d{1,2}:?\d{0,2}\s?(AM|PM)\b/i.test(t));assert.deepEqual(errors,[]);await page.close()});
test('region multi-select and clear filters',async()=>{const {page}=await app();await page.locator('#regionPicker summary').click();await page.locator('[data-region="East Bay"]').check();await page.locator('[data-region="South Bay"]').check();assert.equal(await page.locator('[data-region]:checked').count(),2);assert.match(await page.locator('#regionSummary').innerText(),/2 regions selected/);await page.locator('#clearFilters').click();assert.equal(await page.locator('[data-region]:checked').count(),0);assert.match(await page.locator('#regionSummary').innerText(),/All Bay Area/);await page.close()});
test('city multi-select narrows results and supports multiple cities',async()=>{const {page}=await app();await page.waitForFunction(()=>document.querySelectorAll('#cityOptions [data-city]').length>0);const boxes=page.locator('#cityOptions [data-city]');const available=await boxes.count();assert.ok(available>1,'city options should be populated from event data');const first=boxes.nth(0),second=boxes.nth(1);const city1=await first.getAttribute('data-city'),city2=await second.getAttribute('data-city');await page.locator('#cityPicker summary').click();await first.check();const oneCount=Number((await page.locator('#count').innerText()).match(/\d+/)[0]);assert.match(await page.locator('#citySummary').innerText(),/1 cities selected/);await second.check();const twoCount=Number((await page.locator('#count').innerText()).match(/\d+/)[0]);assert.match(await page.locator('#citySummary').innerText(),/2 cities selected/);assert.ok(twoCount>=oneCount,'adding another city should retain events from the first city');await page.locator('#clearFilters').click();assert.equal(await page.locator('[data-city]:checked').count(),0);assert.match(await page.locator('#citySummary').innerText(),/All cities/);assert.ok(city1&&city2);await page.close()});
test('category multi-select combines with region filter',async()=>{const {page}=await app();await page.locator('#categoryPicker summary').click();await page.locator('[data-category]').nth(0).check();await page.locator('[data-category]').nth(1).check();assert.equal(await page.locator('[data-category]:checked').count(),2);assert.match(await page.locator('#categorySummary').innerText(),/2 categories selected/);await page.locator('#regionPicker summary').click();await page.locator('[data-region="East Bay"]').check();assert.equal(await page.locator('[data-region]:checked').count(),1);await page.close()});
test('distance filter is available and clear filters resets it',async()=>{const {page}=await app();await page.locator('#distance').selectOption('20');assert.equal(await page.locator('#distance').inputValue(),'20');await page.locator('#clearFilters').click();assert.equal(await page.locator('#distance').inputValue(),'all');assert.ok(await page.locator('#useLocation').count());assert.match(await page.locator('#locationStatus').innerText(),/location/i);await page.close()});
test('date presets and a specific date update result counts',async()=>{const {page,errors}=await app();for(const v of ['tomorrow','thisWeekend','nextWeekend','7','30','all']){await page.locator('#when').selectOption(v);assert.match(await page.locator('#count').innerText(),/^\d+ events/)}const d=await page.evaluate(async()=>{const j=await(await fetch('./data/events.json')).json();return j.events.find(e=>e.start)?.start?.slice(0,10)});if(d){await page.locator('#specificDate').fill(d);assert.match(await page.locator('#count').innerText(),/^\d+ events/)}assert.deepEqual(errors,[]);await page.close()});
test('list, calendar, map and planner tabs switch',async()=>{const {page}=await app();for(const v of ['calendar','map','planner','list']){await page.locator('[data-view="'+v+'"]').click();const s=v==='list'?'#eventlist':'#'+v;await page.waitForFunction(sel=>!document.querySelector(sel).classList.contains('hidden'),s);assert.ok(await page.locator(s).isVisible())}await page.close()});
test('itinerary add, persistence and removal',async()=>{const {page}=await app();assert.ok(await page.locator('#eventlist [data-add]').count()>0);await page.locator('#eventlist [data-add]').first().click();await page.locator('[data-view="planner"]').click();assert.equal(await page.locator('#planner li').count(),1);await page.reload();await page.waitForFunction(()=>!document.querySelector('#count')?.textContent.includes('Loading'));await page.locator('[data-view="planner"]').click();assert.equal(await page.locator('#planner li').count(),1);await page.locator('#planner [data-remove]').click();assert.match(await page.locator('#planner').innerText(),/blank canvas/);await page.close()});
test('personal source add, persistence and removal',async()=>{const {page}=await app();await page.locator('#sourceurl').fill('https://example.org/events');await page.locator('#sourcename').fill('Browser test source');await page.locator('#sourceform button').click();assert.match(await page.locator('#sourcelist').innerText(),/Browser test source/);await page.reload();await page.waitForFunction(()=>!document.querySelector('#count')?.textContent.includes('Loading'));assert.match(await page.locator('#sourcelist').innerText(),/Browser test source/);await page.locator('#sourcelist [data-del-source]').click();assert.doesNotMatch(await page.locator('#sourcelist').innerText(),/Browser test source/);await page.close()});

test('weekly family picks render with source links and transparent reasons',async()=>{const {page,errors}=await app();assert.ok(await page.locator('#picklist .pick-card').count()>0);assert.ok(await page.locator('#picklist .pick-card a').first().getAttribute('href'));assert.ok((await page.locator('#picklist .pick-card small').first().innerText()).length>0);await page.locator('[data-view="calendar"]').click();assert.ok(await page.locator('#picks').evaluate(el=>el.classList.contains('hidden')));await page.locator('[data-view="list"]').click();assert.ok(await page.locator('#picks').isVisible());assert.deepEqual(errors,[]);await page.close()});

test('advanced discovery review workflow is not shown in the family-facing app',async()=>{const {page,errors}=await app();assert.equal(await page.locator('#discovery').count(),0);assert.ok(await page.locator('#health').isVisible());assert.match(await page.locator('#health').innerText(),/(coverage is incomplete|collection is running)/i);assert.deepEqual(errors,[]);await page.close()});
test('Home Depot Kids Workshop appears for South Bay and San Jose filters',async()=>{const {page,errors}=await app();await page.locator('#regionPicker summary').click();await page.locator('[data-region="South Bay"]').check();await page.locator('#cityPicker summary').click();await page.locator('#cityOptions [data-city="San Jose"]').check();const card=page.locator('#eventlist .event').filter({hasText:'Claw Machine Bank'});assert.equal(await card.count(),1);assert.match(await card.first().innerText(),/Jan 2|9:00 AM|Free/i);assert.match(await card.first().innerText(),/San Jose/);const event=await page.evaluate(async()=>{const feed=await(await fetch('./data/events.json')).json();return feed.events.find(e=>e.title.includes('Claw Machine Bank'))});assert.equal(event.start,'2027-01-02T09:00:00-08:00');assert.equal(event.end,'2027-01-02T12:00:00-08:00');assert.equal(event.price,'Free');assert.deepEqual(errors,[]);await page.close()});
test('review processor requires verified source and explicit event date before approval',async()=>{const {execFileSync}=require('node:child_process');const fs=require('node:fs');const path=require('node:path');const script=path.join(__dirname,'..','scripts','process_event_review.py');const py=String.raw`import importlib.util
s=importlib.util.spec_from_file_location("review",r"${script}")
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
f=m.fields_from_body(chr(10).join(["Candidate ID: abc","Decision: approve","Event date (YYYY-MM-DD): 2027-01-10"]))
assert f["candidate id"]=="abc" and f["decision"]=="approve"
try: m.safe_url("not-a-url","Primary event URL")
except ValueError: pass
else: raise AssertionError("invalid source URL accepted")`;execFileSync('python',['-c',py]);});

test('collector rejects telephone links, contact numbers and closure notices but keeps real events',async()=>{
 const {execFileSync}=require('node:child_process');
 const script=require('node:path').join(__dirname,'..','scripts','collect_events.py');
 const py=String.raw`import importlib.util
s=importlib.util.spec_from_file_location("collector",r"${script}")
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
bad=[
 {"title":"(408) 262-1171","source_url":"tel:(408)%20262-1171"},
 {"title":"(510) 667-7900","source_url":"https://example.org/location"},
 {"title":"Milpitas Library Closed for New Year's Day","source_url":"https://example.org/event/closure"},
 {"title":"Regular Park Hours","source_url":"https://example.org/calendar/hours"},
]
good=[
 {"title":"LEGO Winter Wonderland","source_url":"https://example.org/events/lego"},
 {"title":"New Year's Day Celebrations","source_url":"https://example.org/events/new-year"},
]
assert all(m.is_non_event_record(x) for x in bad)
assert not any(m.is_non_event_record(x) for x in good)`;
 execFileSync('python',['-c',py]);
});
