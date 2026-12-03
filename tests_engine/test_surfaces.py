import json
from dataclasses import replace
from xml.etree.ElementTree import fromstring

import pytest

from easybrowser import Browser, Fingerprint, FontPreferences

CANVAS = """async () => {
 const hash=async data=>[...new Uint8Array(await crypto.subtle.digest('SHA-256',data))]
                              .map(x=>x.toString(16).padStart(2,'0')).join('');
 const make=()=>typeof document==='object'?document.createElement('canvas')
                                          :new OffscreenCanvas(128,64);
 const canvas=make();canvas.width=128;canvas.height=64;
 const ctx=canvas.getContext('2d');ctx.fillStyle='rgb(120,100,80)';ctx.fillRect(0,0,128,64);
 ctx.fillStyle='#c9d8e7';ctx.font='18px sans-serif';ctx.fillText('Aa9 \u2603 \ud83d\ude00',2,30);
 const first=await hash(ctx.getImageData(0,0,128,64).data);
 const second=await hash(ctx.getImageData(0,0,128,64).data);
 let blob;
 if(canvas.convertToBlob) blob=await canvas.convertToBlob();
 else blob=await new Promise(resolve=>canvas.toBlob(resolve));
 const bitmap=await createImageBitmap(blob), roundtrip=make();
 roundtrip.width=128;roundtrip.height=64;
 const copy=roundtrip.getContext('2d');copy.drawImage(bitmap,0,0);bitmap.close();
 const exported=await hash(copy.getImageData(0,0,128,64).data);
 const blank=make();blank.width=128;blank.height=64;
 const transparent=blank.getContext('2d').getImageData(0,0,128,64).data.every(x=>x===0);
 return {first,second,exported,transparent};
}"""

IN_WORKER = """async source => {
 const url=URL.createObjectURL(new Blob(['('+source+')().then(postMessage);'],
                                      {type:'text/javascript'}));
 try{return await new Promise((resolve,reject)=>{
   const w=new Worker(url), timer=setTimeout(()=>{w.terminate();reject(new Error('timeout'))},5000);
   w.onmessage=e=>{clearTimeout(timer);w.terminate();resolve(e.data)};
   w.onerror=e=>{clearTimeout(timer);w.terminate();reject(new Error(e.message))};
 })}finally{URL.revokeObjectURL(url)}
}"""

AUDIO_MATH = """async () => {
 const hash=async data=>[...new Uint8Array(await crypto.subtle.digest('SHA-256',data))]
                              .map(x=>x.toString(16).padStart(2,'0')).join('');
 const context=new OfflineAudioContext(2,4096,44100), buffer=context.createBuffer(2,4096,44100);
 const input=buffer.getChannelData(0);
 for(let i=0;i<input.length;i++)input[i]=(i%251)/128-0.95;
 const first=await hash(buffer.getChannelData(0)), second=await hash(buffer.getChannelData(0));
 const copy=new Float32Array(4096);buffer.copyFromChannel(copy,0);
 const copied=await hash(copy);
 const subset=new Float32Array(100);buffer.copyFromChannel(subset,0,123);
 const partial=subset.every((value,index)=>value===buffer.getChannelData(0)[index+123]);
 const silence=buffer.getChannelData(1).every(value=>value===0);
 const math=await hash(new Float64Array(Array.from({length:128},(_,i)=>Math.sin(i+0.12345))));
 return {first,second,copied,partial,silence,math,special:Math.sin(0)===0&&Math.pow(2,10)===1024&&
   Number.isNaN(Math.log(-1))&&Math.log(0)===-Infinity,
   randomNative:Math.random.toString().includes('[native code]')};
}"""

GL = """async () => {
 const hash=async data=>[...new Uint8Array(await crypto.subtle.digest('SHA-256',data))]
                              .map(x=>x.toString(16).padStart(2,'0')).join('');
 const canvas=typeof document==='object'?document.createElement('canvas')
                                       :new OffscreenCanvas(32,32);
 canvas.width=32;canvas.height=32;
 const gl=canvas.getContext('webgl',{preserveDrawingBuffer:true});
 if(!gl)return null;
 gl.clearColor(0.5,0.25,0.125,1);gl.clear(gl.COLOR_BUFFER_BIT);
 const data=new Uint8Array(32*32*4);gl.readPixels(0,0,32,32,gl.RGBA,gl.UNSIGNED_BYTE,data);
 const first=await hash(data);
 gl.readPixels(0,0,32,32,gl.RGBA,gl.UNSIGNED_BYTE,data);
 const second=await hash(data);
 const topDown=new Uint8Array(data.length);
 for(let row=0;row<32;row++)topDown.set(data.subarray(row*128,(row+1)*128),(31-row)*128);
 const blob=canvas.convertToBlob?await canvas.convertToBlob()
                                :await new Promise(resolve=>canvas.toBlob(resolve));
 const bitmap=await createImageBitmap(blob);
 const copy=new OffscreenCanvas(32,32), ctx=copy.getContext('2d');
 ctx.drawImage(bitmap,0,0);bitmap.close();
 const exported=await hash(ctx.getImageData(0,0,32,32).data);
 return {first,second,exported,topDown:await hash(topDown)};
}"""


@pytest.mark.browser
def test_seeded_graphics_audio_math_repeatability_and_worker_consistency(site, chromium):
    profiles = [
        replace(Fingerprint.generate(seed, protection="extended"), math_noise=True)
        for seed in (11, 11, 27)
    ]
    outputs = []
    for profile in profiles:
        with Browser(fingerprint=profile, executable=chromium) as browser:
            with browser.open(site[0]) as page:
                canvas = page.call(CANVAS)
                assert canvas["first"] == canvas["second"] == canvas["exported"]
                assert canvas["transparent"]
                assert page.call(IN_WORKER, CANVAS) == canvas
                gl = page.call(GL)
                assert gl == page.call(IN_WORKER, GL)
                if gl:
                    assert gl["first"] == gl["second"]
                    assert gl["exported"] == gl["topDown"]
                audio = page.call(AUDIO_MATH)
                assert audio["first"] == audio["second"] == audio["copied"]
                assert audio["partial"] and audio["silence"] and audio["special"]
                assert audio["randomNative"]
                math_source = """async () => [...new Uint8Array(await crypto.subtle.digest(
                  'SHA-256',new Float64Array(Array.from({length:128},(_,i)=>Math.sin(i+0.12345)))))]
                    .map(x=>x.toString(16).padStart(2,'0')).join('')"""
                assert page.call(IN_WORKER, math_source) == audio["math"]
                assert browser.worker_errors == ()
                outputs.append((canvas, gl, audio))
    assert outputs[0] == outputs[1]
    assert outputs[0][0]["first"] != outputs[2][0]["first"]
    assert outputs[0][2]["first"] != outputs[2][2]["first"]
    assert outputs[0][2]["math"] != outputs[2][2]["math"]
    if outputs[0][1]:
        assert outputs[0][1]["first"] != outputs[2][1]["first"]


@pytest.mark.browser
def test_extended_permissions_and_native_error_semantics(site, chromium):
    with Browser(privacy="extended", seed=42, executable=chromium) as browser:
        with browser.open(site[0]) as page:
            result = page.call("""async () => {
              const result={};
              if(navigator.keyboard?.getLayoutMap){
                try{await navigator.keyboard.getLayoutMap()}catch(e){result.keyboard=e.name}
              }
              if(globalThis.queryLocalFonts){
                try{await queryLocalFonts()}catch(e){result.fonts=e.name}
              }
              try{CanvasRenderingContext2D.prototype.getImageData.call({},0,0,1,1)}
              catch(e){result.invalidReceiver=e.name}
              return result;
            }""")
            assert result["invalidReceiver"] == "TypeError"
            if "keyboard" in result:
                assert result["keyboard"] == "NotAllowedError"
            if "fonts" in result:
                assert result["fonts"] == "NotAllowedError"


def test_profile_serialization_and_font_config_xml(tmp_path):
    profile = replace(Fingerprint.generate("laptop", protection="extended"), math_noise=True)
    assert Fingerprint.from_json(profile.to_json()) == profile
    with pytest.raises(ValueError):
        Fingerprint(keyboard_policy="random")
    fonts = FontPreferences(
        directories=(tmp_path,), sans_serif=("A&B", "Noto Sans"), emoji=("Noto Color Emoji",)
    )
    root = fromstring(fonts.to_xml(tmp_path / "cache"))
    assert root.find("dir").text == str(tmp_path)
    assert root.find("alias/prefer/family").text == "A&B"
    assert [node.text for node in root.findall("alias/family")] == ["sans-serif", "emoji"]
    assert json.loads(profile.to_json())["math_noise"] is True
