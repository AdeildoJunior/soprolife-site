const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const BASE='http://127.0.0.1:18778';
const pages=process.argv.slice(2);
(async()=>{const b=await chromium.launch();let fail=0;
for(const path of pages){
 const ctx=await b.newContext({viewport:{width:390,height:844}});
 let hits=[];ctx.on('request',r=>{if(/googletagmanager|google-analytics|facebook/.test(r.url()))hits.push(r.url())});
 await ctx.route(/googletagmanager|google-analytics|facebook/,r=>r.fulfill({status:200,contentType:'text/javascript',body:'document.cookie="_ga=GA1.1.1; path=/"'}));
 const p=await ctx.newPage();await p.goto(BASE+path,{waitUntil:'networkidle'});
 const pre=hits.length, banner=await p.$('#sl-consent')!==null;
 let res={path,pre,banner};
 if(banner){await p.click('#sl-consent .sl-no');await p.reload({waitUntil:'networkidle'});res.afterDeny=hits.length;
  const prefs=await p.$('[data-cookie-prefs]');res.prefsLink=!!prefs;
  if(prefs){await prefs.click();await p.click('#sl-consent .sl-yes');await p.waitForTimeout(300);res.afterAccept=hits.length;
   res.gaCookie=(await ctx.cookies()).some(c=>c.name==='_ga');
   await p.click('[data-cookie-prefs]');await p.click('#sl-consent .sl-no');res.cookieAfterRevoke=(await ctx.cookies()).some(c=>c.name==='_ga');
   const n=hits.length;await p.reload({waitUntil:'networkidle'});res.afterRevokeReload=hits.length-n;}}
 const ok=res.pre===0&&(!banner||(res.afterDeny===0&&res.prefsLink&&res.afterAccept>0&&res.gaCookie&&!res.cookieAfterRevoke&&res.afterRevokeReload===0));
 if(!ok)fail++;console.log(ok?'OK ':'FAIL',JSON.stringify(res));await ctx.close();}
await b.close();console.log('falhas',fail);})();
