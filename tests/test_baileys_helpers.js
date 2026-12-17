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
    ASK_AKTIF,
    normalisasiNomor,
    apakahOwner,
    identitasBot,
    apakahTagBot,
    apakahReplyKeBot,
    deteksiBalasanKontekstual,
    apakahCaptionUntukAsk,
    bersihkanPemicuAsk,
    klasifikasiPerintahSlash,
    sudahDiprosesPesan,
    siapkanMentionTeks,
    ambilTeksDariIsi,
    konversiTimestampKeWibIso,
    ambilInfoPesan,
    bukaIsiPesan
} = require('../bot-baileys/index');

assert.strictEqual(ASK_AKTIF, true);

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

// 2. Cek deteksi @tag bot & reply ke pesan bot (PN, LID, dan jejak stanzaId)
const sockFake = { user: { id: '628777888999:14@s.whatsapp.net', lid: '44556677:2@lid' } };
assert.deepStrictEqual(identitasBot(sockFake).phoneDigits, '628777888999');
assert.strictEqual(apakahTagBot(sockFake, { mentionedJid: ['628777888999@s.whatsapp.net'] }), true);
assert.strictEqual(apakahTagBot(sockFake, { mentionedJid: ['44556677@lid'] }), true);
assert.strictEqual(apakahTagBot(sockFake, { mentionedJid: ['628111111111@s.whatsapp.net'] }), false);

const jejakFake = new Set(['BOT_MSG_99']);
assert.strictEqual(
    apakahReplyKeBot(sockFake, { quotedMessage: { conversation: 'hi' }, participant: '628777888999@s.whatsapp.net' }, jejakFake),
    true
);
assert.strictEqual(
    apakahReplyKeBot(sockFake, { quotedMessage: { conversation: 'hi' }, participant: '44556677@lid' }, jejakFake),
    true
);
assert.strictEqual(
    apakahReplyKeBot(sockFake, { quotedMessage: { conversation: 'hi' }, stanzaId: 'BOT_MSG_99', participant: '' }, jejakFake),
    true
);
assert.strictEqual(
    apakahReplyKeBot(sockFake, { quotedMessage: { conversation: 'hi' }, participant: '628111111111@s.whatsapp.net' }, jejakFake),
    false
);

// 3. Aksi kontekstual via Reply (approval, koreksi bank #gN, hapus pesan AI)
assert.deepStrictEqual(
    deteksiBalasanKontekstual('gas', '🛡️ *Persetujuan Outbox AI (A12)*\nReply ok/tolak', true, true),
    { tipe: 'approve', code: 'A12', setuju: true }
);
assert.deepStrictEqual(
    deteksiBalasanKontekstual('ok', '🛡️ *Persetujuan Outbox Fairy (A15)*\nReply ok/tolak', true, true),
    { tipe: 'approve', code: 'A15', setuju: true }
);
assert.deepStrictEqual(
    deteksiBalasanKontekstual('tolak', 'Balas */setuju A7* atau */tolak A7*', true, true),
    { tipe: 'approve', code: 'A7', setuju: false }
);
assert.deepStrictEqual(
    deteksiBalasanKontekstual('jajan', '🏦 Transaksi BNI #g3 Rp40.000 (Alat)', true, true),
    { tipe: 'proses', teks: '/koreksi #g3 jajan' }
);
assert.deepStrictEqual(
    deteksiBalasanKontekstual('ganti ke makan', '🏦 Transaksi BNI #g4 Rp20.000 (Alat)', true, true),
    { tipe: 'proses', teks: '/koreksi #g4 jajan' }
);
assert.deepStrictEqual(
    deteksiBalasanKontekstual('hapus', 'Afirmatif, Master.', true, true),
    { tipe: 'clear_quoted' }
);
// Non-owner tidak boleh memicu aksi kontekstual owner
assert.strictEqual(
    deteksiBalasanKontekstual('ok', '🛡️ *Persetujuan Outbox Fairy (A12)*', false, true),
    null
);

// 4. Deteksi caption foto untuk Fairy AI vs Scan Struk
assert.strictEqual(apakahCaptionUntukAsk(''), false);
assert.strictEqual(apakahCaptionUntukAsk('struk indomaret qris'), false);
assert.strictEqual(apakahCaptionUntukAsk('jelaskan error di screenshot ini'), true);
assert.strictEqual(apakahCaptionUntukAsk('ini tanaman apa?'), true);
assert.strictEqual(apakahCaptionUntukAsk('! analisis grafik ini'), true);

// 5. Pembersihan pemicu /ask dan @tag bot
assert.strictEqual(bersihkanPemicuAsk('/ask siapa penemu python?', sockFake), 'siapa penemu python?');
assert.strictEqual(bersihkanPemicuAsk('@628777888999 jelaskan hukum newton', sockFake), 'jelaskan hukum newton');
assert.strictEqual(bersihkanPemicuAsk('@44556677 /ask ringkas grup', sockFake), 'ringkas grup');

// 6. Konversi @Nama menjadi mention asli + proteksi email & code block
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

// 7. Unwrapping ephemeral / quoted text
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

// 8. Klasifikasi perintah slash (bantuan publik vs admin vs owner-only vs /ask)
assert.strictEqual(klasifikasiPerintahSlash('/bantuan'), 'bantuan');
assert.strictEqual(klasifikasiPerintahSlash('/help'), 'bantuan');
assert.strictEqual(klasifikasiPerintahSlash('/menu@bot'), 'bantuan');
assert.strictEqual(klasifikasiPerintahSlash('/ask off'), 'admin_ask');
assert.strictEqual(klasifikasiPerintahSlash('/clear 2'), 'admin_ask');
assert.strictEqual(klasifikasiPerintahSlash('/persona reset'), 'admin_ask');
assert.strictEqual(klasifikasiPerintahSlash('/setuju A12'), 'admin_ask');
assert.strictEqual(klasifikasiPerintahSlash('/game status'), 'game_local');
assert.strictEqual(klasifikasiPerintahSlash('/game saran bj A 6 vs 6'), 'game_local');
assert.strictEqual(klasifikasiPerintahSlash('/stopgame'), 'game_local');
assert.strictEqual(klasifikasiPerintahSlash('/saldo'), 'owner_slash');
assert.strictEqual(klasifikasiPerintahSlash('/out 15rb kopi'), 'owner_slash');
assert.strictEqual(klasifikasiPerintahSlash('/play lofi'), 'owner_slash');
assert.strictEqual(klasifikasiPerintahSlash('/ask halo fairy'), null);
assert.strictEqual(klasifikasiPerintahSlash('halo biasa'), null);

// 9. Deduplikasi message ID agar pesan yang sama tidak diproses 2 kali
const jejakDup = new Set();
assert.strictEqual(sudahDiprosesPesan('MSG_UNIK_1', jejakDup), false);
assert.strictEqual(sudahDiprosesPesan('MSG_UNIK_1', jejakDup), true);
assert.strictEqual(sudahDiprosesPesan('MSG_UNIK_2', jejakDup), false);
assert.strictEqual(sudahDiprosesPesan('', jejakDup), false);

// 10. Ekstraksi teks format bot game WA (buttons, template, list, interactive) & konversi timestamp WIB
assert.strictEqual(
    ambilInfoPesan({
        buttonsMessage: { contentText: '🎡 Roulette Hasil: 🔴 17', footerText: 'BotCasino' }
    }).teks,
    '🎡 Roulette Hasil: 🔴 17\nBotCasino'
);
assert.strictEqual(
    ambilTeksDariIsi({
        templateMessage: {
            hydratedTemplate: {
                hydratedTitleText: '🃏 BLACKJACK',
                hydratedContentText: 'Hasil: Menang!',
                hydratedFooterText: 'Saldo +500'
            }
        }
    }),
    '🃏 BLACKJACK\nHasil: Menang!\nSaldo +500'
);
assert.strictEqual(
    ambilTeksDariIsi({
        listMessage: { title: 'Menu Casino', description: 'Pilih permainan', footerText: 'Bot' }
    }),
    'Menu Casino\nPilih permainan\nBot'
);
assert.strictEqual(
    ambilTeksDariIsi({
        interactiveMessage: {
            header: { title: 'Roulette' },
            body: { text: 'Landed on ⚫ 8 Black' },
            footer: { text: 'Spin lagi' }
        }
    }),
    'Roulette\nLanded on ⚫ 8 Black\nSpin lagi'
);
assert.strictEqual(konversiTimestampKeWibIso(1765774800), '2025-12-15T12:00:00+07:00');
assert.strictEqual(konversiTimestampKeWibIso({ low: 1765774800, high: 0 }), '2025-12-15T12:00:00+07:00');

console.log('ALL BAILEYS HELPER TESTS PASSED');
