<template>
  <div class="brand-lockup" :class="{ compact }">
    <svg class="brand-symbol" viewBox="0 0 56 32" aria-hidden="true">
      <circle cx="39" cy="8" r="5" />
      <path d="M4 22.5c8.5-1.2 12.1-10.8 20-10.8 6.2 0 8 5.8 13.5 5.8 4.4 0 7.3-2.9 14.5-2.1" />
      <path d="M4 27c10-3.4 20.2-2.6 30.4-1.4 6.3.8 11.4.3 17.6-1.9" />
      <path class="brand-route" d="M7 22.3c-1.8-2.6-1.5-5.2.7-6.2 2.1-.9 4.1.5 4.1 2.6 0 2.2-2.2 3.7-4.8 5.8" />
    </svg>
    <span class="brand-name">乐享旅途</span>
  </div>
</template>

<script setup>
defineProps({ compact: { type: Boolean, default: false } })
</script>

<style scoped>
.brand-lockup { display: inline-flex; align-items: center; gap: 11px; color: var(--ink); }
.brand-symbol { width: 50px; height: 30px; overflow: visible; }
.brand-symbol circle { fill: var(--sand); opacity: .9; }
.brand-symbol path { fill: none; stroke: var(--deep-teal); stroke-width: 1.55; stroke-linecap: round; stroke-linejoin: round; }
.brand-symbol .brand-route { stroke: var(--muted-sage); stroke-width: 1.25; }
.brand-name { font-family: var(--font-display); font-size: 22px; font-weight: 650; letter-spacing: .04em; white-space: nowrap; }
.compact { gap: 8px; }
.compact .brand-symbol { width: 39px; height: 24px; }
.compact .brand-name { font-size: 18px; }
</style>
