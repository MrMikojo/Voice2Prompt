const { spawn } = require('child_process');
const path = require('path');
const fs = require('fs');
const { coordinatePrompt } = require('./coordinator');

function runRecorder() {
    return new Promise((resolve, reject) => {
        const recorderPath = path.join(__dirname, 'recorder.py');
        const pythonProcess = spawn('python', [recorderPath]);

        let stdoutData = '';
        let stderrData = '';

        pythonProcess.stdout.on('data', (data) => {
            const chunk = data.toString();
            stdoutData += chunk;
            process.stdout.write(chunk);
        });

        pythonProcess.stderr.on('data', (data) => {
            const chunk = data.toString();
            stderrData += chunk;
            process.stderr.write(chunk);
        });

        pythonProcess.on('close', (code) => {
            if (code !== 0) {
                return reject(new Error(`Recorder exited with code ${code}: ${stderrData}`));
            }

            const startMarker = '---RAW_TRANSCRIPT_START---';
            const endMarker = '---RAW_TRANSCRIPT_END---';
            const startIndex = stdoutData.indexOf(startMarker);
            const endIndex = stdoutData.indexOf(endMarker);

            if (startIndex !== -1 && endIndex !== -1) {
                const transcript = stdoutData.substring(startIndex + startMarker.length, endIndex).trim();
                resolve(transcript);
            } else {
                reject(new Error('Could not parse transcript from recorder output.'));
            }
        });
    });
}

function copyToClipboard(text) {
    try {
        const proc = spawn('clip');
        proc.stdin.write(text);
        proc.stdin.end();
        console.log('[Voice2Prompt] ✨ Copied directly to your system clipboard! Just press Ctrl+V in OpenCode.');
    } catch (e) {
        console.error('[Voice2Prompt] Could not copy to clipboard automatically:', e.message);
    }
}

async function main() {
    console.log('=== OpenCode Voice-to-Prompt Add-on ===');
    try {
        const rawTranscript = await runRecorder();
        console.log(`\n[Voice2Prompt] Raw Transcript: "${rawTranscript}"`);

        const finalPrompt = await coordinatePrompt(rawTranscript);

        console.log('\n========================================');
        console.log('YOUR GENERATED OPENCODE PROMPT:');
        console.log('========================================');
        console.log(finalPrompt);
        console.log('========================================\n');

        const outputPath = path.join(__dirname, 'latest_prompt.txt');
        fs.writeFileSync(outputPath, finalPrompt, 'utf8');
        
        // Automatically copy to clipboard for instant pasting
        copyToClipboard(finalPrompt);

    } catch (error) {
        console.error('[Voice2Prompt] Error:', error.message);
        process.exit(1);
    }
}

if (require.main === module) {
    main();
}

module.exports = { main };
