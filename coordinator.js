const fs = require('fs');
const path = require('path');
const http = require('http');

const DICT_PATH = path.join(__dirname, 'user_dictionary.json');

function loadDictionary() {
    try {
        if (fs.existsSync(DICT_PATH)) {
            const data = fs.readFileSync(DICT_PATH, 'utf8');
            return JSON.parse(data);
        }
    } catch (e) {
        console.error('Failed to load user dictionary:', e);
    }
    return { mappings: {} };
}

function saveDictionary(dictData) {
    try {
        fs.writeFileSync(DICT_PATH, JSON.stringify(dictData, null, 2), 'utf8');
    } catch (e) {
        console.error('Failed to save user dictionary:', e);
    }
}

function coordinatePrompt(rawTranscript, model = 'qwen3.5:4b') {
    return new Promise((resolve) => {
        const dictObj = loadDictionary();
        const mappings = dictObj.mappings || {};

        let preprocessed = rawTranscript;
        for (const [spoken, intended] of Object.entries(mappings)) {
            if (rawTranscript.toLowerCase().includes(spoken.toLowerCase())) {
                preprocessed = preprocessed.replace(new RegExp(spoken, 'gi'), intended);
            }
        }

        const systemPrompt = `You are a Request Coordinator AI for OpenCode. Your job is to take raw, possibly imperfect speech-to-text transcripts of a developer speaking their request, apply developer intent and context, and output a clean, precise, professional, and well-structured prompt ready for an AI coding assistant.

User Dictionary (known phrase mappings):
${JSON.stringify(mappings, null, 2)}

Rules:
1. Translate spoken shorthand or mishearings into precise technical instructions.
2. Keep the core intent intact.
3. Output ONLY the final cleaned prompt without conversational filler.`;

        const payload = JSON.stringify({
            model: model,
            prompt: `Raw Transcript: "${preprocessed}"\n\nCleaned Prompt:`,
            system: systemPrompt,
            stream: false
        });

        console.log(`[Coordinator] Sending to local Ollama (HTTP - ${model})...`);

        const req = http.request({
            hostname: '127.0.0.1',
            port: 11434,
            path: '/api/generate',
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'Content-Length': Buffer.byteLength(payload)
            }
        }, (res) => {
            let body = '';
            res.on('data', chunk => body += chunk);
            res.on('end', () => {
                try {
                    const data = JSON.parse(body);
                    const cleanedPrompt = data.response ? data.response.trim() : preprocessed;
                    resolve(cleanedPrompt);
                } catch (e) {
                    console.error('[Coordinator] Failed to parse Ollama response JSON:', e.message);
                    resolve(preprocessed);
                }
            });
        });

        req.on('error', (error) => {
            console.error('[Coordinator] Ollama connection error:', error.message);
            console.log('[Coordinator] Falling back to preprocessed transcript.');
            resolve(preprocessed);
        });

        req.write(payload);
        req.end();
    });
}

module.exports = { coordinatePrompt, loadDictionary, saveDictionary };
