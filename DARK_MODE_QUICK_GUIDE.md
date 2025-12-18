# 🌙 Dark Mode Quick Guide

## How to Use Dark Mode

### 1️⃣ Access the Page
Navigate to: `http://localhost:8000/marketdata/`

### 2️⃣ Toggle Dark Mode
Click the button in the **top-right corner** of the page:
- 🌙 **Light Mode** - Shows moon icon, white cards
- ☀️ **Dark Mode** - Shows sun icon, dark navy cards

### 3️⃣ Your Preference is Saved!
- Theme automatically persists across page refreshes
- No need to toggle every time you visit
- Each browser saves its own preference

---

## What Changed?

### ✅ Full-Width Layout
- No more side spacing
- Page uses entire screen width
- Better use of screen real estate

### ✅ Dark Mode Theme
- **Beautiful dark navy color scheme**
- **Reduced eye strain** in low-light environments
- **All features work** exactly the same
- **Smooth transitions** between themes

### ✅ Smart Toggle Button
- **Fixed position** - Always visible in top-right
- **Glassmorphism design** - Frosted glass effect
- **Hover animation** - Icon rotates
- **Clear labels** - Shows current mode

---

## Color Schemes

### 🌞 Light Mode:
- Background: Purple → Pink → Blue gradient
- Cards: White with glass effect
- Text: Dark gray (easy to read)
- Perfect for daytime use

### 🌙 Dark Mode:
- Background: Deep navy gradient
- Cards: Dark navy with enhanced blur
- Text: Light gray (reduced brightness)
- Perfect for nighttime trading

---

## Keyboard Tips

### Toggle Dark Mode:
- Click the toggle button
- Or bookmark this JavaScript:
  ```
  javascript:document.body.classList.toggle('dark-mode')
  ```

### Force Refresh (if CSS not updating):
- **Windows/Linux:** Ctrl + Shift + R
- **Mac:** Cmd + Shift + R

---

## Troubleshooting

### Button not visible?
- Check top-right corner of page
- May be hidden if window is too narrow
- Try scrolling to top of page

### Theme not persisting?
- Check browser allows localStorage
- Clear browser cache and try again
- Check browser console for errors (F12)

### Colors look wrong?
- Hard refresh browser (Ctrl+Shift+R)
- Clear browser cache
- Ensure you're using a modern browser

---

## Browser Support

✅ Chrome/Edge 90+
✅ Firefox 88+
✅ Safari 14+
✅ Mobile browsers

---

**Enjoy your new dark mode experience!** 🎉

For technical details, see: `DARK_MODE_IMPLEMENTATION.md`
