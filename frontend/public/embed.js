/*!
 * Folio PDF embed helper.
 *
 *   <div id="viewer"></div>
 *   <script src="https://YOUR-FOLIO-HOST/embed.js"></script>
 *   <script>
 *     const viewer = FolioEmbed.create(document.getElementById('viewer'), {
 *       fileId: '0123…',          // required: a file id returned by POST /api/files
 *       page: 3,                  // start page
 *       toolbar: true,            // false hides the toolbar
 *       download: true,           // false hides the download button
 *       print: true,              // false hides the print button
 *       search: true,             // false hides the search box
 *       open: true,               // false hides "Open in Folio"
 *       zoom: 'width',            // 'width' | 'page' | percentage (e.g. 125)
 *       theme: 'auto',            // 'auto' | 'light' | 'dark'
 *       q: '',                    // search on load
 *       width: '100%', height: '600px', title: 'PDF document',
 *       baseUrl: ''               // defaults to the origin this script was loaded from
 *     })
 *     viewer.on('ready', (e) => console.log(e.pageCount))
 *     viewer.on('page', (e) => console.log(e.page))
 *     viewer.on('selection', (e) => console.log(e.text))
 *     viewer.goto(5); viewer.search('total'); viewer.setZoom('page'); viewer.destroy()
 *   </script>
 *
 * Events: ready, page, selection, searchresults, error, and '*' for all of them.
 */
(function () {
  'use strict'
  if (window.FolioEmbed && window.FolioEmbed.version) return

  var script = document.currentScript
  var scriptOrigin = ''
  try {
    if (script && script.src) scriptOrigin = new URL(script.src, location.href).origin
  } catch (e) {
    scriptOrigin = ''
  }

  var FLAGS = ['toolbar', 'download', 'print', 'search', 'open']

  function buildSrc(base, opts) {
    var params = new URLSearchParams()
    FLAGS.forEach(function (k) {
      if (opts[k] === false) params.set(k, '0')
    })
    if (opts.page && opts.page > 1) params.set('page', String(Math.floor(opts.page)))
    if (opts.zoom && opts.zoom !== 'width') params.set('zoom', String(opts.zoom))
    if (opts.theme && opts.theme !== 'auto') params.set('theme', opts.theme)
    if (opts.q) params.set('q', String(opts.q))
    if (location.origin && location.origin !== 'null') params.set('origin', location.origin)
    var qs = params.toString()
    return base + '/embed/' + encodeURIComponent(opts.fileId) + (qs ? '?' + qs : '')
  }

  function create(target, options) {
    var el = typeof target === 'string' ? document.querySelector(target) : target
    if (!el) throw new Error('FolioEmbed.create: container element not found')
    var opts = options || {}
    if (!opts.fileId) throw new Error('FolioEmbed.create: fileId is required')

    var base = String(opts.baseUrl || scriptOrigin || location.origin).replace(/\/+$/, '')
    var origin = new URL(base, location.href).origin

    var iframe = document.createElement('iframe')
    iframe.src = buildSrc(base, opts)
    iframe.title = opts.title || 'PDF document'
    iframe.setAttribute('allow', 'fullscreen; clipboard-write')
    iframe.setAttribute('loading', opts.lazy === false ? 'eager' : 'lazy')
    iframe.style.border = '0'
    iframe.style.display = 'block'
    iframe.style.maxWidth = '100%'
    iframe.style.width = opts.width || '100%'
    iframe.style.height = opts.height || '600px'
    el.appendChild(iframe)

    var listeners = {}
    var ready = false
    var queue = []

    function emit(type, data) {
      ;(listeners[type] || []).slice().forEach(function (fn) {
        try {
          fn(data)
        } catch (err) {
          setTimeout(function () {
            throw err
          })
        }
      })
    }

    function onMessage(e) {
      if (e.source !== iframe.contentWindow || e.origin !== origin) return
      var d = e.data
      if (!d || typeof d !== 'object' || d.source !== 'folio-embed' || typeof d.type !== 'string') return
      if (d.type === 'ready' && !ready) {
        ready = true
        queue.splice(0).forEach(send)
      }
      emit(d.type, d)
      emit('*', d)
    }
    window.addEventListener('message', onMessage)

    function send(msg) {
      if (!ready || !iframe.contentWindow) {
        queue.push(msg)
        return
      }
      iframe.contentWindow.postMessage(msg, origin)
    }

    return {
      iframe: iframe,
      on: function (type, fn) {
        ;(listeners[type] = listeners[type] || []).push(fn)
        var self = this
        return function () {
          self.off(type, fn)
        }
      },
      off: function (type, fn) {
        listeners[type] = (listeners[type] || []).filter(function (f) {
          return f !== fn
        })
      },
      goto: function (page) {
        send({ type: 'goto', page: page })
      },
      search: function (q) {
        send({ type: 'search', q: String(q == null ? '' : q) })
      },
      setZoom: function (zoom) {
        send({ type: 'zoom', zoom: zoom })
      },
      destroy: function () {
        window.removeEventListener('message', onMessage)
        listeners = {}
        queue = []
        if (iframe.parentNode) iframe.parentNode.removeChild(iframe)
      },
    }
  }

  window.FolioEmbed = { version: '1.0.0', create: create }
})()
