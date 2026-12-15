const assert = require('assert');
const Module = require('module');
const origLoad = Module._load;
Module._load = function (request, parent, isMain) {
    try {
        return origLoad.call(this, request, parent, isMain);
    } catch (err) {
        if (request === '@whiskeysockets/baileys') {
            return {
                default: () => ({}),
                useMultiFileAuthState: async () => ({}),
                DisconnectReason: { loggedOut: 401, connectionReplaced: 440 },
                downloadMediaMessage: async () => Buffer.alloc(0),
                fetchLatestBaileysVersion: async () => ({ version: [2, 3000, 1], isLatest: true }),
                fetchLatestWaWebVersion: async () => ({ version: [2, 3000, 1], isLatest: true })
            };
        }
        if (request === 'qrcode-terminal') return { generate: () => {} };
        if (request === 'pino') return () => ({ level: 'silent' });
        throw err;
    }
};

const {
    normalisasiNomor,
    apakahOwner,
    identitasBot,
    apakahTagBot,
    bersihkanPemicuAsk,
    siapkanMentionTeks,
    ambilInfoPesan,
    bukaIsiPesan
} = require('../bot-baileys/index');

const wl = {
    nomorSet: new Set(['628123456789']),
    jidLangsungSet: new Set(['999111222@lid']),
    grupSet: new Set(),
    nomorUtama: '628123456789'
};

// 1. Cek owner DM & grup (PN + LID)
assert.strictEqual(apakahOwner({ key: { remoteJid: '628123456789@s.whatsapp.net' } }, wl), true);
assert.strictEqual(apakahOwner({ key: { remoteJid: '628999999999@s.whatsapp.net' } }, wl), false);
assert.strictEqual(
    apakahOwner({ key: { remoteJid: '12345@g.us', participant: '555@lid', participantAlt: '08123456789@s.whatsapp.net' } }, wl),
    true
);
assert.strictEqual(
    apakahOwner({ key: { remoteJid: '12345@g.us', participant: '888@lid' } }, wl),
    false
);

// 2. Cek deteksi @tag bot lewat phone ID maupun LID Baileys v7
const sockFake = { user: { id: '628777888999:14@s.whatsapp.net', lid: '44556677:2@lid' } };
assert.deepStrictEqual(identitasBot(sockFake).phoneDigits, '628777888999');
assert.strictEqual(apakahTagBot(sockFake, { mentionedJid: ['628777888999@s.whatsapp.net'] }), true);
assert.strictEqual(apakahTagBot(sockFake, { mentionedJid: ['44556677@lid'] }), true);
assert.strictEqual(apakahTagBot(sockFake, { mentionedJid: ['628111111111@s.whatsapp.net'] }), false);

// 3. Pembersihan pemicu /ask dan @tag bot
assert.strictEqual(bersihkanPemicuAsk('/ask siapa penemu python?', sockFake), 'siapa penemu python?');
assert.strictEqual(bersihkanPemicuAsk('@628777888999 jelaskan hukum newton', sockFake), 'jelaskan hukum newton');
assert.strictEqual(bersihkanPemicuAsk('@44556677 /ask ringkas grup', sockFake), 'ringkas grup');

// 4. Konversi @Nama menjadi mention asli + proteksi email & code block
const peserta = [
    { jid: '628111111@s.whatsapp.net', display_name: 'Budi Santoso', push_name: 'Budi' },
    { jid: '778899@lid', display_name: 'Andi Wijaya', push_name: 'Andi' }
];
const resMention = siapkanMentionTeks(
    'Halo @Budi dan @Andi Wijaya, email admin@budi.com serta ```@Budi``` tetap utuh.',
    peserta
);
assert.strictEqual(
    resMention.text,
    'Halo @628111111 dan @778899, email admin@budi.com serta ```@Budi``` tetap utuh.'
);
assert.deepStrictEqual(
    resMention.mentions.slice().sort(),
    ['628111111@s.whatsapp.net', '778899@lid'].sort()
);

// 5. Unwrapping ephemeral / quoted text
const pesanWrapped = bukaIsiPesan({
    ephemeralMessage: {
        message: {
            extendedTextMessage: {
                text: '/clear 2',
                contextInfo: {
                    stanzaId: 'MSG_TARGET_1',
                    quotedMessage: { conversation: 'Ini jawaban AI sebelumnya' }
                }
            }
        }
    }
});
const info = ambilInfoPesan(pesanWrapped);
assert.strictEqual(info.teks, '/clear 2');
assert.strictEqual(info.quotedText, 'Ini jawaban AI sebelumnya');
assert.strictEqual(info.contextInfo.stanzaId, 'MSG_TARGET_1');
assert.strictEqual(normalisasiNomor('0812-3456-789'), '628123456789');

console.log('ALL BAILEYS HELPER TESTS PASSED');
