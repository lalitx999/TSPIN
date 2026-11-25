/* ==========================================================================
   Shared helpers for TSPI AI Chat (/ai/ & /patient/assistant/)
   ========================================================================== */
window.TspiAssistantUtils = (function () {
    // หัวข้อไทยและอังกฤษต้องตรงกับ ai_service/kanda.py และ ASSISTANT_GENERAL_HEADING(_EN) ใน main.py
    const GENERAL_HEADINGS = ['ข้อมูลทั่วไปเพิ่มเติม', 'General information'];
    const CARE_MARKERS = ['ท่านสามารถเข้ามาพบแพทย์ที่', 'You are welcome to see a doctor at'];
    const AXIS_MARKERS = ['ผลจับคู่หลักฐานกับ 39 แกน (ยังไม่ให้คะแนน)', 'Evidence mapped to the 39 axes (not scored)'];

    function firstIndex(text, markers) {
        const hits = markers.map((mk) => text.indexOf(mk)).filter((at) => at >= 0);
        return hits.length ? Math.min(...hits) : -1;
    }

    function parseParts(m) {
        const full = (m && m.content ? String(m.content) : '').replace(/\*\*/g, '').trim();
        const careAt = firstIndex(full, CARE_MARKERS);
        const care = careAt >= 0 ? full.slice(careAt).trim() : '';
        const beforeCare = careAt >= 0 ? full.slice(0, careAt).trim() : full;
        const axisAt = firstIndex(beforeCare, AXIS_MARKERS);
        const axes = axisAt >= 0 ? beforeCare.slice(axisAt).trim() : '';
        const text = axisAt >= 0 ? beforeCare.slice(0, axisAt).trim() : beforeCare;
        if (m && m.kind === 'general') {
            return { clinic: '', general: text.replace(/(?:ข้อมูลทั่วไปเพิ่มเติม|General information)[^:\n]*:\s*/, '').trim(), axes, care };
        }
        const at = firstIndex(text, GENERAL_HEADINGS);
        if (at < 0) return { clinic: text, general: '', axes, care };
        return {
            clinic: text.slice(0, at).trim(),
            general: text.slice(at).replace(/^[^:\n]*:?\s*/, '').trim(),
            axes,
            care,
        };
    }

    function parseBlocks(text) {
        const segs = (line) => line.split(/(\[\d+\])/).filter(Boolean)
            .map((t) => (/^\[\d+\]$/.test(t) ? { cite: Number(t.slice(1, -1)) } : { t }));
        const out = [];
        for (const raw of (text || '').split('\n')) {
            const line = raw.trim();
            if (!line) continue;
            const li = line.match(/^(?:[-•*]|\d+[.)])\s+(.*)$/);
            if (li) {
                const last = out[out.length - 1];
                if (last && last.type === 'ul') last.items.push(segs(li[1]));
                else out.push({ type: 'ul', items: [segs(li[1])] });
            } else {
                out.push({ type: 'p', items: [segs(line)] });
            }
        }
        return out;
    }

    function autoGrow(el) {
        if (!el) return;
        el.style.height = 'auto';
        el.style.height = Math.min(el.scrollHeight, 180) + 'px';
    }

    async function copyText(text) {
        if (!text) return false;
        try {
            await navigator.clipboard.writeText(text);
            return true;
        } catch (e) {
            return false;
        }
    }

    function supportsSpeech() {
        return !!(window.SpeechRecognition || window.webkitSpeechRecognition);
    }

    function createSpeechRecognizer(onText, onState, lang) {
        const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
        if (!SR) return null;
        const rec = new SR();
        rec.lang = lang || 'th-TH';
        rec.interimResults = true;
        rec.continuous = false;
        let finalBuf = '';
        rec.onstart = () => { finalBuf = ''; onState(true, ''); };
        rec.onresult = (ev) => {
            let interim = '';
            for (let i = ev.resultIndex; i < ev.results.length; i++) {
                const t = ev.results[i][0].transcript;
                if (ev.results[i].isFinal) finalBuf += t;
                else interim += t;
            }
            onText((finalBuf + interim).trim(), !!finalBuf);
        };
        const deniedMsg = (lang || '').startsWith('en') ? 'Please allow microphone access in your browser.' : 'กรุณาอนุญาตการใช้ไมโครโฟนในเบราว์เซอร์';
        rec.onerror = (ev) => { onState(false, ev.error === 'not-allowed' ? deniedMsg : ''); };
        rec.onend = () => { onState(false, ''); };
        return rec;
    }

    return { parseParts, parseBlocks, autoGrow, copyText, supportsSpeech, createSpeechRecognizer };
})();

