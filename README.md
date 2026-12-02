# ALIRVANCE — Surabaya River & Flood Early Warning System

ALIRVANCE adalah prototipe pemantauan sungai, pelaporan banjir, dan koordinasi petugas Surabaya. Data sensor, bobot rute, serta prediksi pada prototipe ini adalah simulasi, bukan informasi darurat atau lalu lintas langsung.

## Menjalankan aplikasi

1. Pasang Python 3.10 atau lebih baru jika memakai Firebase; SQLite saja dapat dijalankan dengan Python 3.9.
2. Buka terminal di folder proyek ini.
3. Jalankan `python server.py`.
4. Buka `http://127.0.0.1:8000` di browser. Jangan membuka `index.html` langsung atau memakai Live Server karena login dan database dilayani oleh API lokal.
5. Database SQLite dibuat otomatis di `data/alirvance.sqlite3` saat server pertama kali dijalankan.

## Mengaktifkan Firebase Firestore

State bersama aplikasi dapat disimpan di Cloud Firestore, sementara akun demo dan sesi login tetap disimpan lokal di SQLite.

1. Buat database lewat Firebase Console → **Build → Firestore Database → Create database**.
2. Unduh private key service account dari **Project settings → Service accounts → Generate new private key**. Simpan file JSON di luar folder proyek dan jangan unggah atau kirim file ini.
3. Pasang dependensi dari terminal proyek: `pip install -r requirements.txt`.
4. Di PowerShell, atur lokasi file key sebelum menjalankan server:

   ```powershell
   $env:ALIRVANCE_FIREBASE_CREDENTIALS = 'C:\Users\ASUS\Downloads\nama-file-service-account.json'
   python server.py
   ```

   Ganti path contoh dengan lokasi JSON milikmu. Jalankan perintah ini di terminal yang sama setiap kali memulai server.

Jika Firestore kosong dan SQLite sudah memiliki state, server menyalin snapshot SQLite ke Firestore satu kali saat mulai. Jika variabel kredensial tidak diatur, aplikasi tetap memakai SQLite. Private key hanya dipakai oleh server Python; jangan letakkan di `js/firebase.js` atau `index.html`.

### Lampiran foto

Foto dikompresi maksimal 600 KB lalu disimpan sebagai dokumen terpisah di koleksi Firestore `alirvanceMedia`; state utama hanya menyimpan ID/path foto. Unggah dan baca foto lewat API server dengan sesi login. Ini menghindari menyimpan gambar di dalam dokumen state utama dan tidak memerlukan aktivasi Firebase Storage. Firestore membatasi tiap dokumen hingga 1 MiB, sehingga ukuran foto dibatasi sebelum penyimpanan. [Batas Firestore](https://firebase.google.com/docs/firestore/quotas)

Server lokal dibatasi ke komputer ini secara default. Untuk demonstrasi dengan perangkat lain dalam satu jaringan, jalankan `python server.py --host 0.0.0.0` dan buka alamat IP komputer server pada perangkat lain. Gunakan hanya jaringan tepercaya; konfigurasi demonstrasi ini memakai HTTP dan belum ditujukan untuk data pribadi atau penggunaan produksi.

## Akun demo

| Peran | Email | Kata sandi |
|---|---|---|
| Warga | `warga@alirvance.demo` | `Warga123!` |
| Admin | `admin@alirvance.demo` | `Admin123!` |
| Petugas | `petugas@alirvance.demo` | `Petugas123!` |

Akun disimpan di tabel `users`; kata sandi disimpan sebagai hash PBKDF2, dan setiap login memperoleh token sesi tersendiri. Warga dapat mendaftar dari halaman masuk; peran admin dan petugas masih akun demo yang dibuat server. Semua peran memakai state bersama agar laporan, tindakan admin, dan tindak lanjut petugas terlihat pada sesi lain. State tersimpan di Firestore jika server dijalankan dengan kredensial Firebase; selain itu state berada di SQLite. Pendaftaran ini belum memakai verifikasi email atau pemulihan kata sandi.

## Struktur data di dalam alur aplikasi

Struktur data dipakai langsung pada halaman kerja, bukan dikumpulkan pada satu menu demonstrasi:

- **Stack:** perubahan status laporan disimpan sebagai aksi undo. Admin dapat membatalkan perubahan terakhir di halaman **Laporan**.
- **Queue:** laporan baru otomatis masuk antrean di halaman **Laporan**. Admin dapat mengambil laporan tertua (FIFO) atau mendahulukan kategori risiko tinggi.
- **Linked list:** aktivitas laporan dan penanganan otomatis ditambahkan pada daftar **Aktivitas Terbaru** di halaman ringkasan Admin. Daftar dapat dicari dan node aktivitas dapat dihapus.
- **Rekursi dan tree:** hierarki wilayah sampai pos pantau ditampilkan pada halaman **Pos Sungai & Ambang**. Memilih pos pada hierarki membuka pemantauan pos tersebut.
- **Graph berbobot:** setiap baris laporan Admin menyediakan tindakan **Rute Posko** untuk menghitung rute simulasi dari wilayah laporan menuju Posko Rescue 112.
- **Database multi-user:** SQLite menyimpan akun dan sesi. State bersama memakai Firestore (jika dikonfigurasi) atau SQLite, dengan revisi untuk mendeteksi perubahan bersamaan.
- **Foto laporan:** foto yang dipilih dikompresi dan disimpan pada dokumen media Firestore terpisah; state bersama menyimpan path tanpa memuat data gambar.

Rincian operasi, kompleksitas, alasan, keterbatasan, dan skenario demonstrasi ada di [`docs/struktur-data.md`](docs/struktur-data.md).

## Berkas utama

- `index.html` — antarmuka publik, warga, admin, dan petugas.
- `css/style.css` — tampilan aplikasi.
- `js/main.js` — alur fitur, sinkronisasi state, dan integrasi struktur data.
- `js/data-structures.js` — implementasi Stack, Queue, PriorityQueue, LinkedList, RegionTree, dan WeightedGraph.
- `server.py` — server web lokal, API autentikasi SQLite, dan penyimpanan state SQLite/Firestore.
- `requirements.txt` — dependensi Firebase Admin SDK untuk koneksi Firestore.

## Atribusi pustaka

- [Bootstrap](https://getbootstrap.com/) — MIT License.
- [Three.js](https://threejs.org/) — MIT License.
- [Chart.js](https://www.chartjs.org/) — MIT License.
- [Lucide](https://lucide.dev/) — ISC License.
- [Plus Jakarta Sans](https://fonts.google.com/specimen/Plus+Jakarta+Sans) dan [JetBrains Mono](https://fonts.google.com/specimen/JetBrains+Mono) — SIL Open Font License.

## Batas prototipe

Server secara default hanya bisa diakses dari komputer yang menjalankannya. Firebase menyimpan state aplikasi bersama, bukan autentikasi. Data sensor, peta, proyeksi, prioritas antrean, dan eskalasi 112 merupakan simulasi. Menyediakan akses internet untuk banyak pengguna memerlukan server API yang di-host, HTTPS, verifikasi email, pemulihan akun, pembatasan permintaan pendaftaran, serta penguatan keamanan.

Database lokal berisi data demonstrasi pengguna dan proyek. Jangan unggah `data/alirvance.sqlite3` ke repositori.
