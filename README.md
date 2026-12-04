# WeaponMod converter (MHGU)

Tool ini menangani ARC MHGU v0x11, TEX GU v0xA0, referensi tekstur MRL v0x22, dan patch posisi vertex pada MOD MHGU v0xD4. Jalankan command dari root project.

## Persyaratan

- **Windows** disarankan untuk menjalankan `WeaponMod.bat` dan memakai preview audio GUI.
- **Python 3.10 atau lebih baru**, termasuk komponen Tcl/Tk agar GUI berbasis Tkinter dapat berjalan. Saat memasang Python di Windows, gunakan installer yang menyertakan Tcl/Tk.
- **Library Python:** NumPy, Pillow, dan SciPy. Instal dengan:

  ```powershell
  py -m pip install numpy Pillow scipy
  ```

- **Blender** diperlukan untuk alur impor/ekspor model, inspeksi, dan preview. Pilih executable Blender saat GUI pertama kali dibuka; path-nya disimpan di `setup.json`.
- **FFmpeg** opsional, tetapi diperlukan di `PATH` untuk membaca MP3/OGG atau WAV yang bukan PCM 8/16-bit.
- **MMD Tools** opsional, hanya diperlukan jika mengimpor model PMX; instal dan aktifkan add-on tersebut di Blender yang dipilih.

Converter ARC/TEX/MRL dan perintah yang tidak memakai GUI Blender tidak memerlukan instalasi Blender. File ARC sumber tetap diperlukan sebagai input project.

## Command penting

### 1. Ekstrak ARC

Jangan mengedit arsip sumber secara langsung. Ekstrak ke folder kerja:

```powershell
py .\WeaponMod\weaponmod_converter.py arc-unpack .\WeaponMod\001.arc .\WeaponMod\work\001
```

Folder kerja berisi `_weaponmod_manifest.json`, yang menyimpan urutan entry dan informasi untuk mengemas ulang ARC.

## GUI

Untuk memakai converter tanpa mengetik perintah di terminal, jalankan `WeaponMod.bat` atau:

```powershell
py weaponmod_gui.py
```

Saat pertama kali dibuka, GUI meminta folder ARC yang berisi subfolder kategori senjata dan path executable Blender. Kedua path divalidasi lalu disimpan di `setup.json` pada root project; pembukaan berikutnya memakai setup tersebut. `setup.json` diabaikan Git karena berisi path khusus komputer ini. Jika lokasi ARC atau Blender berubah, perbarui atau hapus file itu lalu buka GUI kembali.

Halaman awal menampilkan project yang memiliki manifest ARC di `work/`, dengan tombol **Buat project baru** dan **Load project**. Saat membuat project, pilih tipe senjata, ARC beserta nama senjatanya, lalu nama project; folder dibuat otomatis di `work/<nama project>`. Project lama yang belum memiliki metadata workflow meminta tipe senjata dan ARC satu kali saat pertama kali di-load. Setelah project dibuka, modeling, tekstur, build, dan ekspor tersedia dalam satu halaman scrollable; pilih file MOD yang diedit dari dropdown di bagian atas. Tombol **Keluar dari project** kembali ke halaman daftar. Daftar MOD ditapis menurut kategori yang dipilih. Untuk setiap entry, impor model melalui Blender, retarget ke skeleton MOD pilihan, lalu bangun MOD; ulangi untuk entry lain. Hasil build muncul di daftar **MOD yang akan dimasukkan ke ARC** dan tetap tersimpan saat pilihan MOD berganti. Pilih hasil pada daftar itu lalu tekan **Hapus pilihan dari daftar ekspor** untuk mengecualikannya tanpa menghapus file output. **Ekspor ARC + ZIP** memasukkan seluruh MOD yang masih ada di daftar beserta aset TEX/MRL masing-masing dan antrean override global. ARC hasil ekspor memakai nama ID tetap di `work/<nama proyek>/generated/<ID>.arc`; ZIP akhir disimpan sebagai `finish/<nama proyek>.zip` dan berisi `<nama proyek>/romfs/nativeNX/arc/weapon/<wXX>/<ID>.arc`. ZIP proyek yang sudah ada akan meminta konfirmasi sebelum diganti. Untuk build ber-mode **reuse** dalam folder weapon yang sama dengan gambar base-color berbeda, ekspor otomatis membuat satu atlas bersama, memetakan ulang UV tiap MOD, dan mengarahkan selector albedo MRL ke atlas. Atlas diperkecil bila sisinya melebihi 2480 px. Konflik override manual atau aset bersama yang tidak dapat dipetakan dengan aman tetap menghentikan ekspor agar tidak ada data yang tertimpa diam-diam. Format yang didukung: BLEND, FBX, PMX, GLB/GLTF, OBJ, DAE, STL, PLY, serta ZIP berisi satu model dan file pendampingnya. Model statis tanpa rig otomatis diberi satu bone root. Build memakai base-color image yang terhubung langsung ke input Base Color material. Mode binding albedo default GUI **reuse** mengganti payload TEX pada path MRL yang sudah ada tanpa menambah entry ARC; jika dibutuhkan, selector albedo dialihkan ke slot bawaan lain yang aman. Path tersebut mungkin dipakai material atau MRL lain, sehingga GUI meminta konfirmasi. Mode **append** menambahkan TEX ke ARC dan memetakan albedo ke slot MRL asli yang aman (slot 1–3), tanpa memperluas tabel MRL bila cukup slot; build berhenti dengan pesan yang jelas jika tidak tersedia slot aman. Ukuran dan jumlah tekstur tidak harus sama dengan template. Saat mengedit tekstur game yang sudah ada, langkah **Tekstur** juga menyediakan encode dan antrean beberapa penggantian TEX. Aksi **Terapkan transparansi (TEX + MRL)** mengatur alpha TEX terpilih dan material MRL yang cocok dengan MOD. Langkah MOD juga dapat menonaktifkan geometri MOD terpilih. Pilihan MOD, antrean hasil build, serta antrean TEX/MRL disimpan dalam `_weaponmod_workflow.json` agar bisa dipulihkan saat proyek dibuka lagi. Semua perubahan menjadi override saat ekspor ARC; file ARC asli dan file hasil ekstrak tetap aman.

Bagian **Suara** membaca slot dari `arc/<wXX>/snd/<ID>.arc`, menampilkan durasi, dan memungkinkan preview suara asli maupun WAV/MP3/OGG pengganti. Saat diantrekan, audio otomatis dikonversi ke WAV PCM mono 48 kHz di `generated/sound_input/`; WAV itu kemudian dikodekan ke format suara SND ARC saat ekspor, bukan dimasukkan sebagai WAV mentah ke game. SND ARC baru ikut dimasukkan ke ZIP pada `arc/weapon/<wXX>/snd/<ID>.arc`, sementara arsip sumber tidak diubah. MP3/OGG dan WAV selain PCM 8/16-bit memerlukan `ffmpeg` di `PATH`.

Sebelum impor model pengganti, pilih MOD asli lalu gunakan **Lihat struktur mesh & bone** untuk memeriksa tabel di GUI atau **Buka model asli di Blender** untuk melihat mesh, armature, albedo asli dari pasangan MRL/TEX, serta normal vertex MOD. Inspector memakai viewport Solid/Texture dan membuka model pada sudut perspektif tiga perempat agar albedo terlihat tanpa kompilasi shader EEVEE yang dapat crash pada driver grafis tertentu. Tekstur tampil pada mesh yang memiliki UV didukung; mesh tanpa UV memakai warna fallback. Normal vertex asli digunakan agar permukaan tidak tampak menggembung akibat penghalusan normal otomatis. Setelah source JSON dibuat, daftar bone sumber ditampilkan dengan dropdown target berisi bone dari MOD asli. Karena format MOD menyimpan index/ID/parent, bukan nama bone yang deskriptif, pilihan target ditampilkan sebagai index, ID, dan parent. Pilih mapping untuk semua bone sebelum retarget manual. Hasil build muncul di daftar **MOD yang akan dimasukkan ke ARC** dan tetap tersimpan saat pilihan MOD berganti. Pilih hasil pada daftar itu lalu tekan **Hapus pilihan dari daftar ekspor** untuk mengecualikannya tanpa menghapus file output. **Ekspor ARC + ZIP** memasukkan seluruh MOD yang masih ada di daftar beserta aset TEX/MRL masing-masing dan antrean override global. ARC hasil ekspor memakai nama ID tetap di `work/<nama proyek>/generated/<ID>.arc`; ZIP akhir disimpan sebagai `finish/<nama proyek>.zip` dan berisi `<nama proyek>/romfs/nativeNX/arc/weapon/<wXX>/<ID>.arc`. ZIP proyek yang sudah ada akan meminta konfirmasi sebelum diganti. Untuk build ber-mode **reuse** dalam folder weapon yang sama dengan gambar base-color berbeda, ekspor otomatis membuat satu atlas bersama, memetakan ulang UV tiap MOD, dan mengarahkan selector albedo MRL ke atlas. Atlas diperkecil bila sisinya melebihi 2480 px. Konflik override manual atau aset bersama yang tidak dapat dipetakan dengan aman tetap menghentikan ekspor agar tidak ada data yang tertimpa diam-diam. Format yang didukung: BLEND, FBX, PMX, GLB/GLTF, OBJ, DAE, STL, PLY, serta ZIP berisi satu model dan file pendampingnya. Model statis tanpa rig otomatis diberi satu bone root. Build memakai base-color image yang terhubung langsung ke input Base Color material. Mode binding albedo default GUI **reuse** mengganti payload TEX pada path MRL yang sudah ada tanpa menambah entry ARC; jika dibutuhkan, selector albedo dialihkan ke slot bawaan lain yang aman. Path tersebut mungkin dipakai material atau MRL lain, sehingga GUI meminta konfirmasi. Mode **append** menambahkan TEX ke ARC dan memetakan albedo ke slot MRL asli yang aman (slot 1–3), tanpa memperluas tabel MRL bila cukup slot; build berhenti dengan pesan yang jelas jika tidak tersedia slot aman. Ukuran dan jumlah tekstur tidak harus sama dengan template. Saat mengedit tekstur game yang sudah ada, langkah **Tekstur** juga menyediakan encode dan antrean beberapa penggantian TEX. Aksi **Terapkan transparansi (TEX + MRL)** mengatur alpha TEX terpilih dan material MRL yang cocok dengan MOD. Langkah MOD juga dapat menonaktifkan geometri MOD terpilih. Pilihan MOD, antrean hasil build, serta antrean TEX/MRL disimpan dalam `_weaponmod_workflow.json` agar bisa dipulihkan saat proyek dibuka lagi. Semua perubahan menjadi override saat ekspor ARC; file ARC asli dan file hasil ekstrak tetap aman.

Isi setiap langkah pada tab **Alur proyek** dapat digulir; pada layar kecil, gunakan scroll mouse atau scrollbar di sisi kanan untuk melihat semua opsi. Tombol biru menandai tindakan utama dalam alur.

Setelah retarget, gunakan tombol GUI **Bandingkan & atur posisi di Blender** untuk membuka scene dengan model MOD asli sebagai wireframe referensi dan model pengganti bertekstur. Buka melalui tombol GUI agar panel WeaponMod terdaftar untuk sesi Blender tersebut; jika membuka `.blend` langsung dari Explorer, panel Python tidak otomatis ikut aktif. Pada scene yang dibuka melalui GUI, tekan `N` di 3D View lalu pilih tab **WeaponMod**. Pilih `WM_ReplacementRoot`, geser dengan `G`, putar dengan `R`, atau ubah ukuran dengan `S`; skala diterapkan di sekitar pusat model agar model tidak menghilang saat diperbesar. Klik **Ekspor Posisi ke Proyek** sebelum membangun MOD; tombol itu menyimpan posisi, rotasi, dan skala. Build berikutnya memakai transform yang diekspor, tanpa mengubah JSON retarget asli. Saat impor FBX/format lain, GUI mencoba menghubungkan tekstur Base Color yang cocok dari folder `textures` paket. File BLEND yang tidak menyertakan image tekstur akan tetap tampil dengan warna material pengganti sampai tekstur tersedia. Path Blender berasal dari `setup.json` dan otomatis diisi pada alur impor/preview.

Untuk prototipe charge aura, setelah impor centang satu atau beberapa mesh blade pada daftar **Charge aura eksperimental**, lalu atur offset tiap mesh dengan slider (0.25–3.0 unit, bertahap 0.25; default 0.5). Saat build, geometri terpilih diduplikasi sebagai overlay sesuai offset dan menggunakan material, draw mode, format vertex, metadata mesh, serta warna vertex additive bawaan MOD. Mesh tanpa centang tidak mendapat aura. Pilihan mesh dan offset tersimpan dalam status workflow. Template harus memiliki tepat satu material `XfB_W__*_add_`, dan seluruh mesh aura terpilih harus memakai Base Color image yang sama. Efek warna saat Spirit/Valor tidak disimulasikan oleh tool; verifikasi hasilnya di game sebelum memakai build final.

Di langkah **Tekstur**, kompresi `auto` memilih BC1 untuk gambar opaque dan BC3 untuk gambar yang memiliki alpha. Pilih batas sisi maksimum secara manual (atau `keep`); gambar hanya diperkecil, rasio aspek dijaga, dan GUI meminta konfirmasi sebelum resize. Pengaturan berlaku untuk encode TEX terpilih dan albedo baru saat build. BC1/BC3 mengurangi ukuran serta bandwidth tekstur; dampak FPS bergantung pada bottleneck game dan tidak dijamin.

Model BLEND, FBX, PMX, GLB/GLTF, OBJ, DAE, STL, atau PLY dapat dipilih langsung atau dibungkus ZIP bersama file tekstur pendampingnya. ZIP harus berisi tepat satu file model yang didukung; folder gambar dan file pendukung lain boleh ikut. Struktur path di dalam ZIP dipertahankan saat ekstraksi ke folder `source_packages`, sehingga referensi tekstur relatif tetap dapat ditemukan Blender. Gambar embedded/packed disimpan ke folder tekstur di samping JSON hasil impor. ZIP tidak otomatis mengganti TEX game; untuk itu gunakan langkah Tekstur setelah impor.

### 2. Lihat dan ekspor tekstur

`tex-info` menampilkan ukuran, format kompresi, serta jumlah mip. `tex-to-png` mengekspor mip terpilih (default mip 0) ke PNG:

```powershell
py .\WeaponMod\weaponmod_converter.py tex-info .\WeaponMod\work\001\weapon\w07\swo001\swo001_BM.tex
py .\WeaponMod\weaponmod_converter.py tex-to-png .\WeaponMod\work\001\weapon\w07\swo001\swo001_BM.tex .\WeaponMod\previews\001\swo001_BM.png
py .\WeaponMod\weaponmod_converter.py tex-to-png .\WeaponMod\work\001\weapon\w07\swo001\swo001_BM+A.tex .\WeaponMod\previews\001\swo001_BM+A.png
```

Preview lengkap tekstur 001 ada di `WeaponMod\previews\001\preview_sheet.png`. Itu adalah layout UV/texture map, bukan render 3D senjatanya.

### 3. Encode PNG kembali ke TEX

Gunakan TEX asli sebagai template untuk memilih format kompresi. Ukuran gambar boleh berbeda; untuk ukuran baru encoder membuat mip penuh dari dimensi sumber, sedangkan ukuran yang sama mempertahankan jumlah mip template. GUI menerima PNG, TGA, JPG/JPEG, atau BMP. Alur terpandu dapat membuat preview dari TEX terpilih, meng-encode gambar menjadi TEX baru, dan mengantrekan beberapa entry untuk ekspor ARC. Alpha gambar hanya bekerja jika format TEX mendukungnya dan material MRL memakai mode blending yang sesuai; transparansi gambar saja dapat terlihat hitam pada material opaque. Di alur terpandu, pilih TEX albedo/base (biasanya berakhiran `_BM`, bukan `_BM+A`) lalu jalankan **Terapkan transparansi (TEX + MRL)**. Opasitas akhir default 50% dan dapat diubah; alpha yang sudah ada dikalikan nilai itu, sehingga cutout alpha tetap ada. Perubahan TEX hanya menulis alpha (blok warna dipertahankan), sementara MRL mengaktifkan blending dan mengurangi refleksi/specular. Aplikasi memeriksa referensi TEX pada MRL lain dan meminta konfirmasi jika tekstur dipakai bersama. MRL weapon dengan layout lain ditolak, bukan dipatch dengan offset perkiraan.

```powershell
py .\WeaponMod\weaponmod_converter.py png-to-tex .\WeaponMod\previews\001\swo001_BM.png .\WeaponMod\work\001\weapon\w07\swo001\swo001_BM_custom.tex --template .\WeaponMod\work\001\weapon\w07\swo001\swo001_BM.tex
py .\WeaponMod\weaponmod_converter.py png-to-tex .\WeaponMod\previews\001\swo001_BM.png .\WeaponMod\work\001\weapon\w07\swo001\swo001_BM_small.tex --template .\WeaponMod\work\001\weapon\w07\swo001\swo001_BM.tex --compression auto --max-dimension 512
Copy-Item .\WeaponMod\work\001\weapon\w07\swo001\swo001_BM_custom.tex .\WeaponMod\work\001\weapon\w07\swo001\swo001_BM.tex -Force
```

`--max-dimension` adalah batas sisi terpanjang dalam piksel dan tidak melakukan upscale. Mode `auto` mempertahankan alpha dengan BC3; BC1 dapat dipilih manual untuk gambar opaque yang lebih kecil.

### 4. Periksa dan ganti referensi MRL bila diperlukan

`mrl-info` menampilkan texture path yang digunakan material. `mrl-replace-texture` mengganti path di MRL; path lama dan baru harus sama panjang. Perintah ini tidak membuat TEX baru atau mengatur mode transparansi material.

```powershell
py .\WeaponMod\weaponmod_converter.py mrl-info .\WeaponMod\work\001\weapon\w07\swo001\ken001.mrl
py .\WeaponMod\weaponmod_converter.py mrl-replace-texture --help
```

Jika mengganti path, pastikan TEX tujuan tersedia dan entry-nya tercantum di manifest sebelum mengemas ARC. `arc-pack` dapat mengganti entry yang ada serta menerima `--add-file` untuk TEX baru; flag/path kompresi ARC yang diperlukan diterapkan otomatis. Satu entry MOD dapat di-override saat pack tanpa mengubah file hasil ekstrak:

```powershell
py .\WeaponMod\weaponmod_converter.py arc-pack .\WeaponMod\work\project .\WeaponMod\custom.arc --replace-entry "weapon\w07\swo025\ken025" --replacement-mod .\WeaponMod\work\generated\ken025_custom.mod
```

Penggantian TEX juga dapat dilakukan satu atau lebih kali dengan `--replace-file`; path entry harus tanpa ekstensi seperti di manifest:

```powershell
py .\WeaponMod\weaponmod_converter.py arc-pack .\WeaponMod\work\project .\WeaponMod\custom.arc --replace-file "weapon\w07\swo025\swo025_BM" .\WeaponMod\work\generated\swo025_BM_custom.tex --replace-file "weapon\w07\swo025\swo025_BM+A" ".\WeaponMod\work\generated\swo025_BM+A_custom.tex"
```

Mode transparan GUI membuat kedua override secara bersamaan. Command berikut tersedia untuk pemakaian manual; TEX harus berformat BC3/RGBA8 dan opasitas dinyatakan dalam persen:

```powershell
py .\WeaponMod\weaponmod_converter.py tex-set-opacity .\WeaponMod\work\025\weapon\w07\swo025\swo025_BM.tex .\WeaponMod\work\generated\swo025_BM_transparent.tex --opacity 50
py .\WeaponMod\weaponmod_converter.py mrl-make-transparent .\WeaponMod\work\025\weapon\w07\swo025\ken025.mrl .\WeaponMod\work\generated\ken025_transparent.mrl
py .\WeaponMod\weaponmod_converter.py arc-pack .\WeaponMod\work\025 .\WeaponMod\025_transparent.arc --replace-file "weapon\w07\swo025\swo025_BM" .\WeaponMod\work\generated\swo025_BM_transparent.tex --replace-file "weapon\w07\swo025\ken025" .\WeaponMod\work\generated\ken025_transparent.mrl
```

### 5. Sembunyikan geometri MOD

Jika bagian weapon harus benar-benar hilang (bukan hanya teksturnya), alur terpandu menyediakan **Hilangkan geometri MOD terpilih**. Operasi ini menulis file MOD baru dengan `index_count` setiap mesh menjadi 0, mempertahankan file dan struktur entry ARC. Metode ini pernah dipakai untuk menghilangkan bentuk serta bayangan; hasil akhir tetap perlu diuji dalam game.

```powershell
py .\WeaponMod\weaponmod_converter.py mod-disable-meshes .\WeaponMod\work\025\weapon\w07\swo025\saya025.mod .\WeaponMod\work\generated\saya025_hidden.mod
```

### 6. Periksa MOD dan patch posisi vertex

`mod-info` menampilkan struktur MOD. Untuk mengubah bentuk melalui Blender, topology dan jumlah mesh/vertex harus tetap sama.

```powershell
py .\WeaponMod\weaponmod_converter.py mod-info .\WeaponMod\work\001\weapon\w07\swo001\ken001.mod
py .\WeaponMod\weaponmod_converter.py mod-patch-vertices `
  .\WeaponMod\work\001\weapon\w07\swo001\ken001.mod `
  .\WeaponMod\work\model\ken001_vertices.json `
  .\WeaponMod\work\001\weapon\w07\swo001\ken001_custom.mod
```

JSON dibuat oleh `export_blender_vertices.py` setelah model disimpan sebagai `ken001.blend`. Di Blender, ubah vertex dalam **Edit Mode**; jangan tambah/hapus vertex atau face dan jangan ubah transform objek. Salin MOD hasil patch ke folder kerja dengan nama aslinya sebelum `arc-pack`.

`mod-patch-vertices` tidak dapat mengganti topology dengan geometri baru dari FBX. Untuk mengganti model dengan topology berbeda diperlukan writer MOD yang lebih umum.

### 7. Impor dan retarget model 3D

Untuk alur terpandu, buka tab **Alur proyek**. Setelah memilih varian dan mengekstrak ARC, pilih file MOD yang akan diganti; file tersebut otomatis menjadi template saat model diimpor. Untuk operasi terpisah, tab **Impor model** juga tersedia untuk memilih model, MOD template, program Blender, dan nama JSON output. Contoh template yang tersedia:

- Greatsword `w01`: `WeaponMod\work\002\weapon\w01\one002\one002.mod`
- Longsword `w07`: `WeaponMod\work\001\weapon\w07\swo001\ken001.mod`

FBX, GLB/GLTF, OBJ, DAE, STL, dan PLY memakai importer Blender. Untuk PMX, aktifkan addon MMD Tools pada Blender yang dipilih. BLEND memuat object dari file project; pastikan file tersebut hanya berisi mesh model yang ingin dipakai. Jika model memiliki beberapa gambar tekstur, masukkan satu model dan semua gambar pendukung dalam satu ZIP; jangan ubah nama/path file yang dirujuk model. Contoh susunan paket:

```text
weapon_source.zip
  model/weapon.fbx
  model/textures/albedo.png
  model/textures/detail.png
```

Pilih ZIP pada field **Model atau paket ZIP**. Alur terpandu mengekstraknya ke `<folder proyek>\source_packages`; tab **Impor model** mengekstrak ke folder `source_packages` di samping JSON output. Ekstraksi menolak path traversal, symlink, ZIP terenkripsi, dan paket dengan lebih dari satu model didukung. Model statis tanpa armature otomatis diberi satu bone root dan semua vertex di-bind rigid ke bone itu; model ber-rig mempertahankan bone/weight sumber. JSON hasil ekspor menyimpan geometri, material, skeleton, weight, dan path base-color yang ditemukan pada link langsung Image Texture → Principled BSDF Base Color. Saat **Alur proyek** membangun MOD, material sumber mendapat TEX dan binding albedo sesuai mode reuse/append. Build mengharuskan path gambar masih tersedia. Map lain seperti normal, roughness, metallic, dan node Base Color yang dikomposisi belum dipetakan ke shader weapon. JSON lama tanpa `material_textures` harus dibuat ulang melalui impor model agar tautan gambar ikut direkam.

Contoh pemakaian langsung untuk model tanpa paket:

```powershell
blender.exe --background --log-level 0 --python-exit-code 1 --python .\WeaponMod\export_weapon_source.py -- --source .\model.fbx --template .\WeaponMod\work\002\weapon\w01\one002\one002.mod --output .\WeaponMod\work\model\greatsword_source.json
```

JSON berisi mesh, UV, material, weight dan skeleton sumber, serta tabel skeleton MOD target. Di tab **Rig & skala**, pilih `auto-root` untuk model dengan satu tulang (dipetakan ke root target), atau buat template map untuk mengisi setiap `target_index` secara manual:

```powershell
py .\WeaponMod\weaponmod_converter.py retarget-map-template .\WeaponMod\json\mod.json .\WeaponMod\json\mod_bone_map.json
```

Indeks target mengikuti urutan tulang pada MOD, mulai dari 0. `fit-template` menghitung skala seragam tanpa menggeser origin. Jika origin model sumber berbeda sehingga fit tersebut gagal, pilih `fit-bounds`: model diskalakan seragam agar muat lalu pusat bounds-nya disejajarkan dengan pusat template. Mode ini memberi titik awal; periksa posisi gagang dan lakukan koreksi `G`/`R`/`S` di Blender sebelum build. `factor` memakai skala manual. Mode otomatis hanya menyimpulkan root untuk skeleton sumber satu tulang; skeleton dengan beberapa tulang harus dipetakan manual ke bone yang ada di template.

Contoh preview MOD template dan retarget otomatis:

```powershell
py .\WeaponMod\weaponmod_converter.py mod-preview-json .\WeaponMod\work\001\weapon\w07\swo001\ken001.mod .\WeaponMod\work\model\ken001_reference.json
py .\WeaponMod\weaponmod_converter.py mod-retarget-json .\WeaponMod\json\mod.json .\WeaponMod\json\mod_retargeted.json --bone-mode auto-root --scale-mode fit-bounds
```

Contoh retarget manual:

```powershell
py .\WeaponMod\weaponmod_converter.py mod-retarget-json .\WeaponMod\json\mod.json .\WeaponMod\json\mod_retargeted.json --bone-mode manual --bone-map .\WeaponMod\json\mod_bone_map.json --scale-mode factor --scale-factor 1.0
```

Hasilnya JSON dengan vertex, normal, dan weight dalam ruang skeleton target—belum MOD siap game. Output ditulis ke file baru dan tidak menimpa input. Alur terpandu melakukan ekspor model dengan MOD yang dipilih sebagai template agar target skeleton dan bounds selalu cocok. Pada GUI, preview Blender dapat mengekspor penyesuaian posisi/rotasi yang kemudian digunakan otomatis ketika MOD dibangun.

### 8. Bangun MOD topology baru (proof of concept)

Writer awal dapat membangun MOD dari JSON retarget untuk mesh dengan satu influence penuh per vertex. Tiap vertex boleh ditargetkan ke bone mana pun pada skeleton MOD; vertex multi-influence masih belum didukung. Setiap mesh hasil dibatasi 65.535 vertex; mesh sumber yang lebih besar otomatis dipecah pada batas triangle, dengan vertex batas diduplikasi agar indeks lokal tetap valid. Writer memakai format one-weight kompatibel dari template jika tersedia; jika template hanya memiliki mesh multi-weight, writer membuat vertex memakai layout one-weight `D877801B` yang didukung. Skeleton, group, dan tabel material tetap dari template. Struktur serta posisi hasil quantization divalidasi ulang. Tab **MOD baru** tetap memakai material template; fitur pengikatan tekstur per-material tersedia di **Alur proyek** ketika MOD, MRL, dan folder hasil ekstrak ARC tersedia:

```powershell
py .\WeaponMod\weaponmod_converter.py mod-build-from-json .\WeaponMod\json\mod_retargeted.json .\WeaponMod\json\mod_custom.mod
```

Build bertekstur dapat memilih kompresi dan batas resolusi albedo:

```powershell
py .\WeaponMod\weaponmod_converter.py mod-build-from-json .\WeaponMod\json\mod_retargeted.json .\WeaponMod\json\mod_custom.mod --mrl-template .\WeaponMod\work\001\weapon\w07\swo001\ken001.mrl --archive-mrl-path "weapon\w07\swo001\ken001" --archive-texture-prefix "weapon\w07\swo001" --texture-compression auto --texture-max-size 512
```

Mode binding CLI default `append` menambahkan TEX baru ke ARC tetapi memakai slot albedo MRL asli yang aman (1–3), sehingga tidak perlu memperluas indeks albedo MRL. Build akan ditolak jika slot aman tidak mencukupi. Untuk mengganti payload pada path TEX bawaan dan mengalihkan selector albedo ke slot bawaan terpisah bila perlu, gunakan `--texture-binding reuse --mask-mode keep`; path tersebut mungkin juga dipakai material/MRL lain:

```powershell
py .\WeaponMod\weaponmod_converter.py mod-build-from-json .\WeaponMod\json\mod_retargeted.json .\WeaponMod\json\mod_custom.mod --mrl-template .\WeaponMod\work\001\weapon\w07\swo001\ken001.mrl --archive-mrl-path "weapon\w07\swo001\ken001" --archive-texture-prefix "weapon\w07\swo001" --texture-binding reuse --mask-mode keep
```

Untuk JSON dengan beberapa target influence per vertex, writer akan menolak input. Pengikatan albedo sumber hanya mendukung satu file Image Texture yang langsung terhubung ke Base Color per material, dan jumlah material sumber harus muat pada slot MRL template. Di tab **Alur proyek**, hasil MOD/MRL/TEX divalidasi lalu dipakai sebagai override; TEX dapat mengganti entry yang sudah ada atau ditambahkan sesuai mode binding. File ekstrak dan ARC asli tetap utuh.

### 9. Kemas ARC dan jalankan tes

```powershell
py .\WeaponMod\weaponmod_converter.py arc-pack .\WeaponMod\work\001 .\WeaponMod\001_custom.arc
py .\WeaponMod\test_weaponmod_converter.py
py .\WeaponMod\test_source_package.py
py .\WeaponMod\test_texture_slots.py
```

Output tidak ditimpa secara default. Gunakan `--force` hanya jika memang ingin mengganti file output yang sudah ada. Uji ARC hasil kemas ulang pada salinan game/mod loader, bukan dengan menimpa arsip asli.

## Command bantuan

```powershell
py .\WeaponMod\weaponmod_converter.py --help
py .\WeaponMod\weaponmod_converter.py arc-unpack --help
py .\WeaponMod\weaponmod_converter.py arc-pack --help
py .\WeaponMod\weaponmod_converter.py tex-to-png --help
py .\WeaponMod\weaponmod_converter.py png-to-tex --help
py .\WeaponMod\weaponmod_converter.py mod-preview-json --help
py .\WeaponMod\weaponmod_converter.py retarget-map-template --help
py .\WeaponMod\weaponmod_converter.py mod-retarget-json --help
py .\WeaponMod\weaponmod_converter.py mod-build-from-json --help
py .\WeaponMod\weaponmod_converter.py mod-disable-meshes --help
```

