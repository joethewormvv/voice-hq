(function(){
  const script=document.currentScript;
  if(!script)return;
  const id=script.getAttribute('data-widget');
  if(!id)return;
  const base=new URL(script.src).origin;
  const button=document.createElement('button');
  button.type='button';button.textContent='Talk to us';button.setAttribute('aria-label','Open AI assistant');
  Object.assign(button.style,{position:'fixed',right:'20px',bottom:'20px',zIndex:'2147483646',border:0,borderRadius:'28px',padding:'15px 20px',background:'#858bff',color:'#10152a',font:'bold 15px Arial',boxShadow:'0 5px 24px #0005',cursor:'pointer'});
  const frame=document.createElement('iframe');frame.title='Business AI assistant';frame.src=base+'/widget/'+encodeURIComponent(id);
  Object.assign(frame.style,{display:'none',position:'fixed',right:'20px',bottom:'82px',width:'min(370px,calc(100vw - 28px))',height:'500px',maxHeight:'calc(100vh - 110px)',border:'1px solid #465574',borderRadius:'16px',zIndex:'2147483645',boxShadow:'0 8px 35px #0006',background:'#10182b'});
  button.addEventListener('click',function(){const open=frame.style.display==='block';frame.style.display=open?'none':'block';button.textContent=open?'Talk to us':'Close assistant'});
  document.body.appendChild(frame);document.body.appendChild(button);
})();