#!/usr/bin/env node
const { main } = require('../index');

main().catch(err => {
    console.error('Voice-to-Prompt Error:', err);
    process.exit(1);
});
