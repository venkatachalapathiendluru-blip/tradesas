/**
 * ============================================
 * PROFESSIONAL MARKET TRACKER - ENHANCED JS
 * Advanced Interactive Dashboard Features
 * ============================================
 */

// ============================================
// DARK MODE MANAGEMENT
// ============================================

function toggleDarkMode() {
  const body = document.body;
  const themeIcon = document.getElementById('theme-icon');
  const themeLabel = document.getElementById('theme-label');

  body.classList.toggle('dark-mode');

  if (body.classList.contains('dark-mode')) {
    themeIcon.className = 'fas fa-sun';
    themeLabel.textContent = 'Dark';
    localStorage.setItem('darkMode', 'enabled');
  } else {
    themeIcon.className = 'fas fa-moon';
    themeLabel.textContent = 'Light';
    localStorage.setItem('darkMode', 'disabled');
  }
}

function loadDarkModePreference() {
  const darkMode = localStorage.getItem('darkMode');
  const body = document.body;
  const themeIcon = document.getElementById('theme-icon');
  const themeLabel = document.getElementById('theme-label');

  if (darkMode === 'enabled') {
    body.classList.add('dark-mode');
    if (themeIcon) themeIcon.className = 'fas fa-sun';
    if (themeLabel) themeLabel.textContent = 'Dark';
  }
}

// Load preference on page load
window.addEventListener('DOMContentLoaded', loadDarkModePreference);

// Keyboard shortcut: Ctrl+Shift+D to toggle dark mode
document.addEventListener('keydown', (e) => {
  if (e.ctrlKey && e.shiftKey && e.key === 'D') {
    e.preventDefault();
    toggleDarkMode();
  }
});

// ============================================
// ACCORDION MANAGEMENT WITH AJAX LOADING
// ============================================

function toggleAccordion(id, button, recordId, interval) {
  const row = document.getElementById(id);
  const allButtons = document.querySelectorAll('.btn-toggle');

  // Close other accordions in the same row
  const allAccordions = document.querySelectorAll('.accordion-content');
  allAccordions.forEach(acc => {
    if (acc.id !== id && acc.id.includes(recordId)) {
      acc.classList.remove('active');
      acc.style.display = 'none';
    }
  });

  // Reset other buttons in the same row
  const rowButtons = button.closest('tr').querySelectorAll('.btn-toggle');
  rowButtons.forEach(btn => {
    if (btn !== button) {
      btn.classList.remove('active');
    }
  });

  // Toggle current accordion
  const isActive = row.classList.contains('active');

  if (isActive) {
    row.classList.remove('active');
    row.style.display = 'none';
    button.classList.remove('active');
  } else {
    // Check if data is already loaded
    const hasData = row.querySelector('table tbody tr');

    if (!hasData) {
      // Show loading state
      button.classList.add('loading');
      button.disabled = true;

      // Load data via AJAX
      loadAccordionData(recordId, interval, row, button);
    } else {
      // Data already loaded, just show
      row.classList.add('active');
      row.style.display = 'table-row-group';
      button.classList.add('active');
    }
  }
}

function loadAccordionData(recordId, interval, row, button) {
  // Get CSRF token
  const csrfToken = getCookie('csrftoken');

  // Fetch data
  fetch(`/marketdata/api/accordion-data/${recordId}/${interval}/`, {
    method: 'GET',
    headers: {
      'X-CSRFToken': csrfToken,
      'Content-Type': 'application/json',
    }
  })
  .then(response => response.json())
  .then(data => {
    if (data.success) {
      // Populate accordion with data
      populateAccordionTable(row, data.records, interval);

      // Show accordion
      row.classList.add('active');
      row.style.display = 'table-row-group';
      button.classList.add('active');
    } else {
      console.error('Failed to load data:', data.error);
      showNotification('Failed to load data', 'error');
    }
  })
  .catch(error => {
    console.error('Error loading accordion data:', error);
    showNotification('Network error while loading data', 'error');
  })
  .finally(() => {
    button.classList.remove('loading');
    button.disabled = false;
  });
}

function populateAccordionTable(row, records, interval) {
  const tbody = row.querySelector('table tbody');
  if (!tbody || !records) return;

  tbody.innerHTML = '';

  records.forEach(record => {
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td>${record.time}</td>
      <td>${record.open}</td>
      <td>${record.high}</td>
      <td>${record.low}</td>
      <td>${record.close}</td>
      <td class="${record.points >= 0 ? 'points-positive' : 'points-negative'}">
        ${record.points >= 0 ? '+' : ''}${record.points}
      </td>
      <td class="${record.decision.toLowerCase()}">${record.decision}</td>
    `;
    tbody.appendChild(tr);
  });
}

// ============================================
// EXPANDABLE ROWS (FII/DII Details)
// ============================================

function toggleExpand(id) {
  const row = document.getElementById(id);
  if (!row) return;

  if (row.style.display === 'none' || !row.style.display) {
    row.style.display = 'table-row';
    // Add animation class
    setTimeout(() => row.classList.add('expanded'), 10);
  } else {
    row.classList.remove('expanded');
    setTimeout(() => row.style.display = 'none', 300);
  }
}

// ============================================
// MODAL MANAGEMENT
// ============================================

function openSummaryModal(date) {
  const modal = document.getElementById('summaryModal');
  const modalBody = document.getElementById('summaryContent');

  if (!modal || !modalBody) return;

  // Show loading state
  modalBody.innerHTML = '<div class="text-center p-5"><div class="spinner"></div><p>Loading summary...</p></div>';

  // Show modal
  const bootstrapModal = new bootstrap.Modal(modal);
  bootstrapModal.show();

  // Get CSRF token
  const csrfToken = getCookie('csrftoken');

  // Fetch summary data
  fetch(`/marketdata/api/summary/${date}/`, {
    method: 'GET',
    headers: {
      'X-CSRFToken': csrfToken,
      'Content-Type': 'application/json',
    }
  })
  .then(response => response.json())
  .then(data => {
    if (data.success) {
      modalBody.innerHTML = data.html;
    } else {
      modalBody.innerHTML = '<div class="alert alert-danger">Failed to load summary</div>';
    }
  })
  .catch(error => {
    console.error('Error loading summary:', error);
    modalBody.innerHTML = '<div class="alert alert-danger">Network error while loading summary</div>';
  });
}

// ============================================
// FORM HANDLING WITH LOADING STATES
// ============================================

function handleFormSubmit(form, buttonSelector) {
  const button = form.querySelector(buttonSelector);
  if (!button) return;

  // Add loading state
  button.classList.add('loading');
  button.disabled = true;

  // Show loading overlay
  showLoadingOverlay();
}

// Update data with loading state
document.addEventListener('DOMContentLoaded', () => {
  const updateForm = document.querySelector('form[name="update_data"]');
  if (updateForm) {
    updateForm.addEventListener('submit', () => {
      handleFormSubmit(updateForm, 'button[name="update_data"]');
    });
  }

  const filterForm = document.querySelector('form[method="get"]');
  if (filterForm) {
    filterForm.addEventListener('submit', () => {
      const button = filterForm.querySelector('button[type="submit"]');
      if (button) {
        button.classList.add('loading');
        button.disabled = true;
      }
    });
  }
});

// ============================================
// LOADING OVERLAY
// ============================================

function showLoadingOverlay() {
  const overlay = document.getElementById('loadingOverlay');
  if (overlay) {
    overlay.classList.add('active');
  }
}

function hideLoadingOverlay() {
  const overlay = document.getElementById('loadingOverlay');
  if (overlay) {
    overlay.classList.remove('active');
  }
}

// Hide overlay on page load
window.addEventListener('load', hideLoadingOverlay);

// ============================================
// SCROLL TO TOP BUTTON
// ============================================

function initScrollToTop() {
  // Create scroll to top button if it doesn't exist
  let scrollBtn = document.querySelector('.scroll-to-top');

  if (!scrollBtn) {
    scrollBtn = document.createElement('button');
    scrollBtn.className = 'scroll-to-top';
    scrollBtn.innerHTML = '↑';
    scrollBtn.setAttribute('aria-label', 'Scroll to top');
    scrollBtn.onclick = scrollToTop;
    document.body.appendChild(scrollBtn);
  }

  // Show/hide based on scroll position
  window.addEventListener('scroll', () => {
    if (window.pageYOffset > 300) {
      scrollBtn.classList.add('visible');
    } else {
      scrollBtn.classList.remove('visible');
    }
  });
}

function scrollToTop() {
  window.scrollTo({
    top: 0,
    behavior: 'smooth'
  });
}

// Initialize on page load
document.addEventListener('DOMContentLoaded', initScrollToTop);

// ============================================
// RESET FUNCTIONALITY
// ============================================

function resetAll() {
  if (confirm('Are you sure you want to reset all filters?')) {
    // Clear URL parameters
    window.location.href = window.location.pathname;
  }
}

// ============================================
// NOTIFICATIONS
// ============================================

function showNotification(message, type = 'success') {
  const container = document.getElementById('message-container') || createNotificationContainer();

  const alert = document.createElement('div');
  alert.className = `alert alert-${type} alert-dismissible fade show shadow-sm`;
  alert.setAttribute('role', 'alert');
  alert.innerHTML = `
    ${message}
    <button type="button" class="btn-close" data-bs-dismiss="alert" aria-label="Close"></button>
  `;

  container.appendChild(alert);

  // Auto-dismiss after 5 seconds
  setTimeout(() => {
    alert.classList.remove('show');
    setTimeout(() => alert.remove(), 300);
  }, 5000);
}

function createNotificationContainer() {
  const container = document.createElement('div');
  container.id = 'message-container';
  container.className = 'alert-container';
  document.body.insertBefore(container, document.body.firstChild);
  return container;
}

// ============================================
// CSRF TOKEN UTILITY
// ============================================

function getCookie(name) {
  let cookieValue = null;
  if (document.cookie && document.cookie !== '') {
    const cookies = document.cookie.split(';');
    for (let i = 0; i < cookies.length; i++) {
      const cookie = cookies[i].trim();
      if (cookie.substring(0, name.length + 1) === (name + '=')) {
        cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
        break;
      }
    }
  }
  return cookieValue;
}

// ============================================
// TABLE SORTING (Optional Feature)
// ============================================

function initTableSorting() {
  const headers = document.querySelectorAll('th.sortable');

  headers.forEach(header => {
    header.addEventListener('click', () => {
      const table = header.closest('table');
      const tbody = table.querySelector('tbody');
      const rows = Array.from(tbody.querySelectorAll('tr:not(.accordion-content):not(.expand-row)'));
      const column = Array.from(header.parentElement.children).indexOf(header);
      const isAscending = header.classList.contains('sort-asc');

      // Remove sort classes from all headers
      headers.forEach(h => h.classList.remove('sort-asc', 'sort-desc'));

      // Sort rows
      rows.sort((a, b) => {
        const aValue = a.children[column].textContent.trim();
        const bValue = b.children[column].textContent.trim();

        // Try to parse as number
        const aNum = parseFloat(aValue.replace(/[^0-9.-]/g, ''));
        const bNum = parseFloat(bValue.replace(/[^0-9.-]/g, ''));

        if (!isNaN(aNum) && !isNaN(bNum)) {
          return isAscending ? bNum - aNum : aNum - bNum;
        }

        // String comparison
        return isAscending
          ? bValue.localeCompare(aValue)
          : aValue.localeCompare(bValue);
      });

      // Update header sort class
      header.classList.add(isAscending ? 'sort-desc' : 'sort-asc');

      // Re-append sorted rows
      rows.forEach(row => tbody.appendChild(row));
    });
  });
}

// Initialize sorting on page load
// document.addEventListener('DOMContentLoaded', initTableSorting);

// ============================================
// TOOLTIP INITIALIZATION
// ============================================

function initTooltips() {
  const tooltipTriggerList = [].slice.call(document.querySelectorAll('[data-bs-toggle="tooltip"]'));
  tooltipTriggerList.map(function (tooltipTriggerEl) {
    return new bootstrap.Tooltip(tooltipTriggerEl);
  });
}

// Initialize tooltips on page load
document.addEventListener('DOMContentLoaded', initTooltips);

// ============================================
// AUTO-DISMISS ALERTS
// ============================================

function autoDismissAlerts() {
  const alerts = document.querySelectorAll('.alert-dismissible');
  alerts.forEach(alert => {
    setTimeout(() => {
      alert.classList.remove('show');
      setTimeout(() => alert.remove(), 300);
    }, 5000);
  });
}

// Auto-dismiss alerts on page load
document.addEventListener('DOMContentLoaded', autoDismissAlerts);

// ============================================
// SMOOTH SCROLL FOR ANCHOR LINKS
// ============================================

document.addEventListener('DOMContentLoaded', () => {
  const anchorLinks = document.querySelectorAll('a[href^="#"]');

  anchorLinks.forEach(link => {
    link.addEventListener('click', (e) => {
      const targetId = link.getAttribute('href');
      if (targetId === '#') return;

      const targetElement = document.querySelector(targetId);
      if (targetElement) {
        e.preventDefault();
        targetElement.scrollIntoView({
          behavior: 'smooth',
          block: 'start'
        });
      }
    });
  });
});

// ============================================
// PERFORMANCE OPTIMIZATIONS
// ============================================

// Debounce function for scroll events
function debounce(func, wait) {
  let timeout;
  return function executedFunction(...args) {
    const later = () => {
      clearTimeout(timeout);
      func(...args);
    };
    clearTimeout(timeout);
    timeout = setTimeout(later, wait);
  };
}

// Lazy load images (if needed)
function lazyLoadImages() {
  const images = document.querySelectorAll('img[data-src]');

  const imageObserver = new IntersectionObserver((entries, observer) => {
    entries.forEach(entry => {
      if (entry.isIntersecting) {
        const img = entry.target;
        img.src = img.dataset.src;
        img.removeAttribute('data-src');
        imageObserver.unobserve(img);
      }
    });
  });

  images.forEach(img => imageObserver.observe(img));
}

// Initialize lazy loading
// document.addEventListener('DOMContentLoaded', lazyLoadImages);

// ============================================
// KEYBOARD SHORTCUTS
// ============================================

document.addEventListener('keydown', (e) => {
  // F key - Focus filter
  if (e.key === 'f' && !e.ctrlKey && !e.metaKey) {
    const filterSelect = document.querySelector('.controls select[name="filter"]');
    if (filterSelect && document.activeElement.tagName !== 'INPUT' && document.activeElement.tagName !== 'SELECT') {
      e.preventDefault();
      filterSelect.focus();
    }
  }

  // R key - Reset filters
  if (e.key === 'r' && e.ctrlKey && e.shiftKey) {
    e.preventDefault();
    resetAll();
  }

  // U key - Update data
  if (e.key === 'u' && e.ctrlKey && e.shiftKey) {
    e.preventDefault();
    const updateButton = document.querySelector('button[name="update_data"]');
    if (updateButton) updateButton.click();
  }
});

// ============================================
// PRINT OPTIMIZATION
// ============================================

window.addEventListener('beforeprint', () => {
  // Close all accordions before printing
  const accordions = document.querySelectorAll('.accordion-content.active');
  accordions.forEach(acc => {
    acc.classList.remove('active');
    acc.style.display = 'none';
  });
});

// ============================================
// INITIALIZATION
// ============================================

console.log('✅ Pro Enhanced Market Tracker JS loaded successfully');
console.log('📌 Keyboard Shortcuts:');
console.log('  - Ctrl+Shift+D: Toggle Dark Mode');
console.log('  - F: Focus Filter');
console.log('  - Ctrl+Shift+R: Reset Filters');
console.log('  - Ctrl+Shift+U: Update Data');
