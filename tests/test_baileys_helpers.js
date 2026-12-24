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
    SYNC_HISTORY,
    PERINTAH_GRUP_AMAN,
    PERINTAH_KLASIK_BOT,
    normalisasiNomor,
    normalisasiLid,
    apakahOwner,
    pelajariLidOwner,
    apakahSesiGameAktif,
    identitasBot,
    deteksiBalasanKontekstual,
    ekstrakPerintahBotPrefix,
    klasifikasiPerintahSlash,
    apakahDokumenExportTxt,
    sudahDiprosesPesan,
    ambilTeksDariIsi,
    konversiTimestampKeWibIso,
    ambilInfoPesan,
    bukaIsiPesan
} = require('../bot-baileys/index');

assert.strictEqual(SYNC_HISTORY, true);
assert.strictEqual(PERINTAH_GRUP_AMAN.has('/cuaca'), true);
assert.strictEqual(PERINTAH_GRUP_AMAN.has('/play'), true);
assert.strictEqual(PERINTAH_GRUP_AMAN.has('/saldo'), false);
assert.strictEqual(PERINTAH_GRUP_AMAN.has('/roulette'), false);
assert.strictEqual(PERINTAH_KLASIK_BOT.has('/saldo'), true);
assert.strictEqual(PERINTAH_KLASIK_BOT.has('/rekap'), true);
assert.strictEqual(PERINTAH_KLASIK_BOT.has('/ask'), false);

const wl = {
    nomorSet: new Set(['628123456789']),
    jidLangsungSet: new Set(['999111222@lid']),
    grupSet: new Set(),
    nomorUtama: '628123456789'
};

// 1. Cek owner DM & grup (PN + LID + auto-learning LID Owner untuk grup Baileys v7)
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
// Auto-learn LID dari DM remoteJidAlt -> langsung dikenali di grup walau tanpa participantAlt!
assert.strictEqual(normalisasiLid('777888:12@lid'), '777888@lid');
assert.strictEqual(
    pelajariLidOwner({ key: { remoteJid: '777888:4@lid', remoteJidAlt: '628123456789@s.whatsapp.net' } }, wl, false),
    true
);
assert.strictEqual(
    apakahOwner({ key: { remoteJid: '12345@g.us', participant: '777888:9@lid' } }, wl),
    true
);

// 2. Identitas bot (PN + LID)
const sockFake = { user: { id: '628777888999:14@s.whatsapp.net', lid: '44556677:2@lid' } };
assert.strictEqual(identitasBot(sockFake).phoneDigits, '628777888999');
assert.strictEqual(identitasBot(sockFake).lidBase, '44556677');

// 3. Aksi kontekstual via Reply (koreksi bank #gN & undo, khusus Owner)
assert.deepStrictEqual(
    deteksiBalasanKontekstual('jajan', '🏦 Transaksi BNI #g3 Rp40.000 (Alat)', true),
    { tipe: 'proses', teks: '/koreksi #g3 jajan' }
);
assert.deepStrictEqual(
    deteksiBalasanKontekstual('ganti ke makan', '🏦 Transaksi BNI #g4 Rp20.000 (Alat)', true),
    { tipe: 'proses', teks: '/koreksi #g4 jajan' }
);
assert.deepStrictEqual(
    deteksiBalasanKontekstual('undo', '🏦 Transaksi BNI #g5 Rp20.000 (Alat)', true),
    { tipe: 'proses', teks: '/undo' }
);
assert.strictEqual(
    deteksiBalasanKontekstual('jajan', '🏦 Transaksi BNI #g3 Rp40.000 (Alat)', false),
    null
);

// 4. Deteksi dokumen .txt Export Chat WA
assert.strictEqual(apakahDokumenExportTxt({ fileName: 'Chat WhatsApp dengan Grup Casino.txt', mimetype: 'text/plain' }), true);
assert.strictEqual(apakahDokumenExportTxt({ fileName: 'arsip.TXT', mimetype: 'application/octet-stream' }), true);
assert.strictEqual(apakahDokumenExportTxt({ fileName: 'foto.pdf', mimetype: 'application/pdf' }), false);

// 5. Unwrapping ephemeral / quoted text
const pesanWrapped = bukaIsiPesan({
    ephemeralMessage: {
        message: {
            extendedTextMessage: {
                text: '/gm status',
                contextInfo: {
                    stanzaId: 'MSG_TARGET_1',
                    quotedMessage: { conversation: '🎡 Roulette Hasil: 🔴 17' }
                }
            }
        }
    }
});
const info = ambilInfoPesan(pesanWrapped);
assert.strictEqual(info.teks, '/gm status');
assert.strictEqual(info.quotedText, '🎡 Roulette Hasil: 🔴 17');
assert.strictEqual(info.contextInfo.stanzaId, 'MSG_TARGET_1');
assert.strictEqual(normalisasiNomor('0812-3456-789'), '628123456789');

// 6. Klasifikasi perintah slash & ekstraksi prefix `/bot ...` untuk grup
assert.strictEqual(klasifikasiPerintahSlash('/bantuan'), 'bantuan');
assert.strictEqual(klasifikasiPerintahSlash('/help'), 'bantuan');
assert.strictEqual(klasifikasiPerintahSlash('/menu@bot'), 'bantuan');
assert.strictEqual(klasifikasiPerintahSlash('/gm rl'), 'game_local');
assert.strictEqual(klasifikasiPerintahSlash('/gm bj 200 20x'), 'game_local');
assert.strictEqual(klasifikasiPerintahSlash('/gm info'), 'game_local');
assert.strictEqual(klasifikasiPerintahSlash('/gm saldo'), 'game_local');
assert.strictEqual(klasifikasiPerintahSlash('/gm menang'), 'game_local');
assert.strictEqual(klasifikasiPerintahSlash('/gm scan'), 'game_local');
assert.strictEqual(klasifikasiPerintahSlash('/auto rl'), 'game_local');
assert.strictEqual(klasifikasiPerintahSlash('/game status'), 'game_local');
assert.strictEqual(klasifikasiPerintahSlash('/stopgame'), 'game_local');
assert.strictEqual(klasifikasiPerintahSlash('/stopauto'), 'game_local');
assert.strictEqual(klasifikasiPerintahSlash('/bot saldo'), 'bot_prefix');
assert.strictEqual(klasifikasiPerintahSlash('/bot out 15rb kopi'), 'bot_prefix');
assert.strictEqual(klasifikasiPerintahSlash('/saldo'), 'owner_slash');
assert.strictEqual(klasifikasiPerintahSlash('/cuaca jakarta'), 'owner_slash');
assert.strictEqual(klasifikasiPerintahSlash('/play lofi'), 'owner_slash');
assert.strictEqual(klasifikasiPerintahSlash('/roulette 100 merah'), 'unknown_slash');
assert.strictEqual(klasifikasiPerintahSlash('/bj 100'), 'unknown_slash');
assert.strictEqual(klasifikasiPerintahSlash('/hit'), 'unknown_slash');
assert.strictEqual(klasifikasiPerintahSlash('/bal'), 'unknown_slash');
assert.strictEqual(klasifikasiPerintahSlash('halo biasa'), null);

assert.strictEqual(ekstrakPerintahBotPrefix('/bot saldo'), '/saldo');
assert.strictEqual(ekstrakPerintahBotPrefix('/bot out 15rb kopi'), '/out 15rb kopi');
assert.strictEqual(ekstrakPerintahBotPrefix('/bot /rekap'), '/rekap');
assert.strictEqual(ekstrakPerintahBotPrefix('/bot 13rb lotek'), '13rb lotek');
assert.strictEqual(ekstrakPerintahBotPrefix('/bot beli kopi 15rb qris'), 'beli kopi 15rb qris');

// 7. Deduplikasi message ID agar pesan yang sama tidak diproses 2 kali
const jejakDup = new Set();
assert.strictEqual(sudahDiprosesPesan('MSG_UNIK_1', jejakDup), false);
assert.strictEqual(sudahDiprosesPesan('MSG_UNIK_1', jejakDup), true);
assert.strictEqual(sudahDiprosesPesan('MSG_UNIK_2', jejakDup), false);
assert.strictEqual(sudahDiprosesPesan('', jejakDup), false);

// 8. Ekstraksi teks format bot game WA (buttons, template, list, interactive) & konversi timestamp WIB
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

// 9. Deteksi sesi Auto-Play aktif untuk Grup maupun Private Chat (DM PN + LID remoteJidAlt)
const setSesi = new Set(['120363000111@g.us', '6281234567890@s.whatsapp.net', '33445566@lid']);
assert.strictEqual(apakahSesiGameAktif({ key: { remoteJid: '120363000111@g.us' } }, setSesi), true);
assert.strictEqual(apakahSesiGameAktif({ key: { remoteJid: '120363999999@g.us' } }, setSesi), false);
assert.strictEqual(apakahSesiGameAktif({ key: { remoteJid: '6281234567890@s.whatsapp.net' } }, setSesi), true);
assert.strictEqual(apakahSesiGameAktif({ key: { remoteJid: '081234567890@s.whatsapp.net' } }, setSesi), true);
assert.strictEqual(
    apakahSesiGameAktif({ key: { remoteJid: '77889900@lid', remoteJidAlt: '6281234567890@s.whatsapp.net' } }, setSesi),
    true
);
assert.strictEqual(apakahSesiGameAktif({ key: { remoteJid: '33445566:5@lid' } }, setSesi), true);
assert.strictEqual(apakahSesiGameAktif({ key: { remoteJid: '628999888777@s.whatsapp.net' } }, setSesi), false);
assert.strictEqual(apakahSesiGameAktif({ key: { remoteJid: '11223344@lid' } }, setSesi), false);

// 10. Ekstraksi contextInfo dari stickerMessage (anti-baca stiker pemain lain di grup!) & fallback LID creds.me
const infoStiker = ambilInfoPesan({
    stickerMessage: {
        mimetype: 'image/webp',
        contextInfo: {
            stanzaId: 'MSG_TOWER_AKIRA_1',
            participant: '44556677@lid'
        }
    }
});
assert.strictEqual(infoStiker.teks, '');
assert.strictEqual(infoStiker.contextInfo.stanzaId, 'MSG_TOWER_AKIRA_1');
assert.strictEqual(infoStiker.contextInfo.participant, '44556677@lid');

const sockCredsOnly = { user: { id: '628777888999:14@s.whatsapp.net' }, authState: { creds: { me: { lid: '99887766:1@lid' } } } };
assert.strictEqual(identitasBot(sockCredsOnly).lidBase, '99887766');

console.log('ALL BAILEYS HELPER TESTS PASSED');
