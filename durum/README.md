# durum/

Fiyat kontrol otomasyonunun kendi kayıtları. **Fiyat içermez**, uygulama okumaz. Botun onaysız commit atabildiği tek klasör budur.

| Dosya | İçerik |
|---|---|
| `son-calisma.json` | Sağlık kaydı (heartbeat), her Actions koşusunda yazılır: tarih, kontrol edilen kaynak sayısı, hata sayısı, kullanılan model |
| `okuma-hatalari.json` | Kaynak (URL) ve kayıt başına ardışık hata günü sayacı; 3. günde issue açılır |
| `birlestirmeler.json` | F2.39: botun kendiliğinden birleştirdiği ve elle kontrole bıraktığı fiyat PR'ları (tarih, PR, kayıtlar, eski → yeni, okuma tarihleri ve modelleri; son 200). Yerel koşu `yerel-birlestirmeler.json`'a yazar. Haftalık özet bunlardan yazılır |
| `sayfa-ozetleri.json` | Her fiyat sayfasındaki fiyat ifadelerinin karması (Gemini erişilemezse "sayfa değişti" yedek kontrolü) |
