let project=null, selected='', player=null, playingNumber=null, pending=0;
let chain=Promise.resolve(), pollBusy=false, continuous=false, playlist=[], sortOrder=null, deletedNumbers=[];
const $=id=>document.getElementById(id);
function message(text,error=false){$('message').textContent=text;$('message').className=error?'error':'';}
async function api(path,body){
  const response=await fetch(path,body?{method:'POST',headers:{'Content-Type':'application/json','X-TTS-Editor':'1'},body:JSON.stringify(body)}:{cache:'no-store'});
  let data;try{data=await response.json();}catch{throw Error('サーバーに接続できません。');}
  if(!response.ok)throw Error(data.detail||'操作に失敗しました。');return data;
}
function hasDraft(){return [...document.querySelectorAll('textarea[data-number]')].some(e=>e.dataset.dirty==='1');}
function stopAudio(){continuous=false;playlist=[];if(player)player.pause();player=null;playingNumber=null;updatePlayButtons();}
function updatePlayButtons(){for(const b of document.querySelectorAll('button[data-play]'))b.textContent=Number(b.dataset.play)===playingNumber?'■ 停止':'▶ 再生';$('stopAll').disabled=!continuous;$('previewPlay').textContent=playingNumber===-1?'■ 停止':'▶ 再生';}
function play(row){
  if(player)player.pause();
  playingNumber=row.number;const audio=new Audio(`/api/audio?folder=${encodeURIComponent(selected)}&number=${row.number}&v=${encodeURIComponent(project.etag)}`);player=audio;updatePlayButtons();
  audio.onended=()=>{if(player!==audio)return;player=null;playingNumber=null;updatePlayButtons();if(continuous)nextTrack();};
  const failed=error=>{if(player!==audio)return;stopAudio();message('音声を再生できません。'+(error?.message||'再読み込みしてください。'),true);};
  audio.onerror=failed;audio.play().catch(failed);
}
function nextTrack(){
  if(!continuous)return;const item=playlist.shift();
  if(!item){continuous=false;updatePlayButtons();message('通し再生が完了しました。');return;}
  const row=project.lines.find(r=>r.number===item.number&&r.file===item.file);
  if(!row){stopAudio();message('一覧が更新されたため通し再生を終了しました。',true);return;}
  message(`${row.number}番を通し再生中`);play(row);
}
function startContinuous(fromNumber=0){
  if(!project||sortOrder!==null)return;
  stopAudio();
  playlist=project.lines.filter(r=>r.audio_exists&&r.number>=fromNumber).sort((a,b)=>a.number-b.number).map(r=>({number:r.number,file:r.file}));
  if(!playlist.length)return message('再生できる音声がありません。');
  continuous=true;nextTrack();
}
function rowStatus(row){if(row.status==='queued')return '待機中';if(row.status==='generating')return '生成中';if(row.status==='failed')return '失敗';if(row.dirty)return '未生成の変更あり';if(!row.audio_exists)return '音声なし';return '完了';}
function control(label,fn,disabled=false){const b=document.createElement('button');b.textContent=label;b.onclick=fn;b.disabled=disabled;return b;}
function render(){
  const container=$('rows');container.replaceChildren();
  const sorting=sortOrder!==null,busy=project?.lines.some(r=>r.busy)||project?.preview?.busy;
  $('playAll').disabled=!project||sorting;$('exportSrt').disabled=!project||sorting||busy||!!pending;$('sortStart').disabled=!project||sorting||busy||!!pending;
  $('sortActions').hidden=!sorting;$('sortStart').hidden=sorting;
  $('newText').disabled=sorting;$('append').disabled=!project||sorting||!!pending;
  $('addOnly').disabled=!project||sorting||!!pending;$('clearText').disabled=sorting||!!pending;
  const preview=project?.preview, previewBusy=preview?.busy||['queued','generating'].includes(preview?.status);
  $('newText').disabled=sorting||!!preview;
  $('append').disabled=!project||sorting||!!pending||!!preview;
  $('addOnly').disabled=!preview||preview.status!=='completed'||previewBusy||sorting||!!pending;
  $('clearText').disabled=previewBusy||sorting||!!pending;
  $('previewPlay').disabled=!preview?.audio_exists||sorting;
  $('previewDownload').disabled=!preview?.audio_exists||previewBusy||sorting||!!pending;
  $('previewStatus').textContent=preview?(preview.error||({queued:'生成待ち',generating:'生成中',completed:'音声を出力済み・リスト未追加',failed:'生成失敗'}[preview.status])):'生成後に再生して確認し、「追加」または「削除」を選んでください。';
  if(!project)return;
  const rows=sorting?sortOrder.map(n=>project.lines.find(r=>r.number===n)):project.lines;
  rows.forEach((row,index)=>{
    const tr=document.createElement('tr'),script=document.createElement('td'),playCell=document.createElement('td'),generateCell=document.createElement('td');
    const meta=document.createElement('div');meta.className='rowmeta';
    const number=document.createElement('strong');number.textContent=sorting?`${index+1}（元 ${row.number}）`:String(row.number);
    const state=document.createElement('span');state.textContent=rowStatus(row);meta.append(number,state);
    const text=document.createElement('textarea');text.value=row.text;text.dataset.number=row.number;text.disabled=row.busy||sorting;text.setAttribute('aria-label',`台本 ${row.number}`);
    text.oninput=()=>{text.dataset.dirty='1';state.textContent='未保存の変更';};
    text.onblur=()=>{if(text.dataset.dirty==='1')save(row.number,text.value);};
    script.append(meta,text);
    const filename=document.createElement('div');filename.className='filename';filename.textContent=row.file;script.append(filename);
    if(row.error){const error=document.createElement('div');error.className='errorText';error.textContent=row.error;script.append(error);}
    const button=control('▶ 再生',()=>{if(playingNumber===row.number){stopAudio();return;}stopAudio();play(row);},!row.audio_exists||sorting);button.dataset.play=row.number;
    const playControls=document.createElement('div');playControls.className='play-controls';
    const continuousButton=control('▶ 連続',()=>startContinuous(row.number),!row.audio_exists||sorting);
    continuousButton.title='この行から連続再生';continuousButton.setAttribute('aria-label',`${row.number}番から連続再生`);
    playControls.append(button,continuousButton);playCell.append(playControls);
    if(sorting){
      generateCell.append(control('↑',()=>move(index,index-1),index===0),control('↓',()=>move(index,index+1),index===rows.length-1));
      generateCell.append(control('削除',()=>{deletedNumbers.push(row.number);sortOrder=sortOrder.filter(n=>n!==row.number);render();message('削除予定にしました。「確定」でtrashへ移動します。');}));
      tr.draggable=true;tr.ondragstart=e=>e.dataTransfer.setData('text/plain',String(row.number));
      tr.ondragover=e=>e.preventDefault();tr.ondrop=e=>{e.preventDefault();const from=sortOrder.indexOf(Number(e.dataTransfer.getData('text/plain')));if(from>=0)move(from,index);};
    }else{
      const regenerate=control(row.busy?'処理中':'再生成',()=>save(row.number,text.value,true),row.busy);regenerate.className='primary';regenerate.onpointerdown=e=>e.preventDefault();generateCell.append(regenerate);
    }
    tr.append(script,playCell,generateCell);container.append(tr);
  });updatePlayButtons();
}
function save(number,text,regenerate=false){
  pending++;message(regenerate?'再生成を予約しています…':'台本を保存しています…');
  chain=chain.then(async()=>{
    project=await api(regenerate?'/api/regenerate':'/api/save',{folder:selected,number,text,etag:project.etag});
    const field=document.querySelector(`textarea[data-number="${number}"]`);if(field&&field.value===text)delete field.dataset.dirty;
    message(regenerate?'再生成を受け付けました。':'台本を保存しました。');
    if(!hasDraft()&&(regenerate||document.activeElement?.tagName!=='TEXTAREA'))render();
  }).catch(e=>message(e.message+' 編集内容を控えてから再読み込みしてください。',true)).finally(()=>{pending--;if(!hasDraft()&&document.activeElement?.tagName!=='TEXTAREA')render();});return chain;
}
async function load(){
  if(pending)return message('保存処理の完了をお待ちください。',true);
  if((hasDraft()||sortOrder)&&!confirm('未保存の編集・並べ替えを破棄して読み込みますか？'))return;
  stopAudio();sortOrder=null;deletedNumbers=[];selected=$('folder').value;
  if(!selected){project=null;render();return message('出力フォルダがありません。');}
  try{project=await api('/api/project?folder='+encodeURIComponent(selected));$('newText').value=project.preview?.text||'';render();message(`${selected} · ${project.lines.length}行 · 生成上限 ${project.max_seconds??120}秒`);}
  catch(e){project=null;render();message(e.message,true);}
}
function move(from,to){if(to<0||to>=sortOrder.length)return;const [item]=sortOrder.splice(from,1);sortOrder.splice(to,0,item);render();}
$('open').onclick=load;$('reload').onclick=load;
$('playAll').onclick=()=>startContinuous();
$('stopAll').onclick=()=>{continuous=false;playlist=[];updatePlayButtons();message('現在の音声が終わったら停止します。');};
$('sortStart').onpointerdown=e=>e.preventDefault();
$('sortStart').onclick=()=>{if(hasDraft()||pending)return message('台本の保存を完了してから並べ替えてください。',true);if(project.lines.some(r=>r.busy)||project.preview?.busy)return message('生成終了後に並べ替えてください。',true);stopAudio();deletedNumbers=[];sortOrder=project.lines.map(r=>r.number);render();message('ドラッグ・↑↓・削除で整理し、「確定」を押してください。');};
$('sortCancel').onclick=()=>{sortOrder=null;deletedNumbers=[];render();message('並べ替え・削除予定をキャンセルしました。');};
$('sortConfirm').onclick=async()=>{if(pending)return;pending++;$('sortConfirm').disabled=true;$('sortCancel').disabled=true;try{project=await api('/api/reorder',{folder:selected,order:sortOrder,delete_numbers:deletedNumbers,etag:project.etag});sortOrder=null;deletedNumbers=[];message('並べ替え・削除と番号・ファイル名の更新が完了しました。');}catch(e){message(e.message,true);}finally{pending--;$('sortConfirm').disabled=false;$('sortCancel').disabled=false;render();}};
$('append').onpointerdown=e=>e.preventDefault();
$('addOnly').onpointerdown=e=>e.preventDefault();
$('append').onclick=()=>previewAction('generate');$('addOnly').onclick=()=>previewAction('accept');
$('clearText').onclick=()=>{if(project?.preview)previewAction('discard');else{$('newText').value='';message('入力欄をクリアしました。');}};
$('previewPlay').onclick=()=>{if(playingNumber===-1){stopAudio();return;}stopAudio();const preview=project?.preview;if(!preview)return;const audio=new Audio(`/api/preview/audio?folder=${encodeURIComponent(selected)}&id=${encodeURIComponent(preview.id)}&v=${encodeURIComponent(project.etag)}`);player=audio;playingNumber=-1;updatePlayButtons();audio.onended=stopAudio;audio.onerror=()=>{stopAudio();message('試聴音声を再生できません。',true);};audio.play().catch(e=>{stopAudio();message(e.message,true);});};
async function previewAction(action){if(pending||sortOrder)return;if(hasDraft())return message('既存の台本を保存してから操作してください。',true);const text=$('newText').value;const id=project.preview?.id;pending++;stopAudio();render();try{project=await api('/api/preview/'+action,{folder:selected,text,id,etag:project.etag});if(action==='generate'){message('音声を生成しています。まだリストには追加されません。');}else{$('newText').value='';message(action==='accept'?'生成済み音声を末尾に追加しました。':'生成済み音声をtrashへ移動しました。');}}catch(e){message(e.message,true);}finally{pending--;render();}}
setInterval(async()=>{
  if(!project||pending||pollBusy||sortOrder||hasDraft()||document.activeElement?.matches('textarea[data-number]'))return;
  pollBusy=true;try{const updated=await api('/api/project?folder='+encodeURIComponent(selected));
    if(updated.etag!==project.etag||updated.preview?.busy!==project.preview?.busy||updated.lines.some((r,i)=>r.busy!==project.lines[i]?.busy)){
      if(player){const old=project.lines.find(r=>r.number===playingNumber),next=updated.lines.find(r=>r.number===playingNumber);if(!next||old?.file!==next.file||old?.seed!==next.seed)stopAudio();}
      if(updated.preview)$('newText').value=updated.preview.text;
      else if(project.preview)$('newText').value='';
      project=updated;render();if(!continuous)message(`${selected} · ${updated.lines.filter(r=>r.status==='completed').length}/${updated.lines.length}行 完了`);
    }
  }catch(e){message(e.message,true);}finally{pollBusy=false;}
},2000);
window.addEventListener('beforeunload',event=>{if(hasDraft()||pending||sortOrder||$('newText').value){event.preventDefault();event.returnValue='';}});
(async()=>{try{const data=await api('/api/folders');for(const folder of data.folders){const option=document.createElement('option');option.value=folder;option.textContent=folder;$('folder').append(option);}if(data.initial)$('folder').value=data.initial;await load();}catch(e){message(e.message,true);}})();

$('previewDownload').onclick=()=>{const preview=project?.preview;if(!preview?.audio_exists)return;const link=document.createElement('a');link.href='/api/preview/audio?folder='+encodeURIComponent(selected)+'&id='+encodeURIComponent(preview.id)+'&download=true';link.download='';document.body.append(link);link.click();link.remove();};

$('exportSrt').onclick=async()=>{
  if(!project||pending||sortOrder!==null)return;
  if(hasDraft())return message('台本の編集を保存してからSRTを書き出してください。',true);
  pending++;render();
  try{
    await api('/api/export/srt',{folder:selected,etag:project.etag});
    message(`${selected}/subtitle.srt に書き出しました。`);
  }catch(error){message(error.message,true);}finally{pending--;render();}
};
