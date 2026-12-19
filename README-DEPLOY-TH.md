# วิธี Deploy (Docker)

1. แตก ZIP นี้ แล้วอัปโหลดไฟล์และโฟลเดอร์ทั้งหมดใน ZIP ไปไว้ที่ root ของ GitHub repository (ต้องเห็น Dockerfile อยู่ระดับเดียวกับ bot.py)
2. เลือก Deploy ด้วย Dockerfile ในแพลตฟอร์มโฮสต์
3. ตั้ง Environment Variables: IQ_EMAIL, IQ_PASSWORD และ ACCOUNT_MODE=PRACTICE (แนะนำให้เริ่ม Demo) รวมถึง Telegram หากใช้งาน
4. ตั้ง Persistent Disk/Volume ที่ /app เพื่อเก็บ users.json, .secret_key, theme_state.json และ static/uploads ไม่ให้หายเมื่อ redeploy
5. เปิด URL ที่แพลตฟอร์มกำหนด

หมายเหตุ: บอทเชื่อมต่อ IQ Option จากเซิร์ฟเวอร์ภายนอก ซึ่งอาจถูกจำกัดโดยเครือข่าย/ผู้ให้บริการ และการ Deploy สำเร็จไม่ได้รับประกันว่า IQ Option API จะเชื่อมต่อได้

ความปลอดภัย: อย่า commit รหัสผ่านหรือ .secret_key ลง GitHub


หมายเหตุ v2: เปลี่ยนการติดตั้ง IQ Option API จากแพ็กเกจ PyPI ชื่อ iqoptionapi ที่ไม่ตรงกับ import ใน bot.py ไปใช้ source repository tag 7.1.1 ซึ่งมีโมดูล iqoptionapi.stable_api ตามเอกสาร upstream
