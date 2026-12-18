
<!-- ===== TORO BULL STAGE (стартовый экран с закреплением) ===== -->
<!-- Сцена-бык вынесена из инлайна (25.09.2026): файлы общие для превью и каталога.
     При ЛЮБОЙ правке сцены бампай ?v= здесь И в bull_frag_final_20260921.html.frag -->
<link rel="stylesheet" href="/static/scene/bull-scene.css?v=36">
<div id="tbPin">
<div id="toroBullStage">
  <div class="tb-stage-fade" aria-hidden="true"></div>
  <!-- Фоновые слои сцены живут в ОДНОЙ статичной обёртке .tb-stage-bg: маска растворения
       (низ сцены уходит в настоящий фон сайта) стоит на обёртке, а не на каждом слое.
       Маска на анимированном песке стоила дорого и глючила подложку у шапки — а на статичной
       обёртке растрируется один раз, песок внутри анимируется как обычно -->
  <div class="tb-stage-bg" aria-hidden="true">
    <div class="tb-stage-grid"></div>
    <div class="tb-sand"></div>
    <div class="tb-arena-shade"></div>
  </div>
  <div class="tb-spark" id="tbSpark"></div>
  <div id="tbScene" aria-hidden="true">
    <canvas id="toroBullCanvas"></canvas>
    <canvas id="tbLiveCanvas"></canvas>
  </div>
  <div class="tb-scroll-hint" id="tbScrollHint"><span>скролл вниз</span><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="square" stroke-linejoin="miter"><path d="M12 3.5v16.5M5.8 13.2l6.2 6.3 6.2-6.3"/></svg></div>
  <div class="tb-card">
    <div class="tb-title">TORO <span>STORE</span></div>
    <div class="tb-sub">ресейл stone island · санкт-петербург</div>
    <div class="tb-window">
      <div class="tb-stack" id="tbStack">
        <div class="tb-feat on">
          <div class="tb-feat-media"><i></i></div>
          <div class="tb-feat-txt">
            <i>01 / подлинность</i>
            <u>Проверяем каждую вещь лично</u>
            <b>Сверяем бирки, швы и фурнитуру с архивом моделей. Все нюансы показываем на фото до покупки.</b>
          </div>
        </div>
        <div class="tb-feat">
          <div class="tb-feat-media tb-media-measure">
            <img data-src="/stone/media/upload_260816172514426385_7b42aa_0_scene2000.avif?v=1" src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7" alt="замеры" decoding="async">
            <svg xmlns="http://www.w3.org/2000/svg" id="tbArrows" class="tb-arrows"></svg>
          </div>
          <div class="tb-feat-txt">
            <i>02 / замеры</i>
            <u>Снимаем размеры сантиметром</u>
            <b>Измеряем плечи, грудь, длину по спинке и рукав для каждой вещи, а не «по бирке». Показываем замеры стрелками на схеме и подсказываем, как вещь сядет на твой размер.</b>
          </div>
        </div>
        <div class="tb-feat">
          <div class="tb-feat-media tb-media-anim">
            <svg viewBox="0 0 800 300" preserveAspectRatio="xMidYMid meet" aria-hidden="true">
              <!-- плотная сетка -->
              <g>
                <line class="tb-grid-line tb-grid-line--faint" x1="0" y1="60" x2="800" y2="60"/>
                <line class="tb-grid-line tb-grid-line--faint" x1="0" y1="120" x2="800" y2="120"/>
                <line class="tb-grid-line tb-grid-line--faint" x1="0" y1="180" x2="800" y2="180"/>
                <line class="tb-grid-line tb-grid-line--faint" x1="0" y1="240" x2="800" y2="240"/>
                <line class="tb-grid-line tb-grid-line--faint" x1="80" y1="0" x2="80" y2="300"/>
                <line class="tb-grid-line tb-grid-line--faint" x1="180" y1="0" x2="180" y2="300"/>
                <line class="tb-grid-line tb-grid-line--faint" x1="280" y1="0" x2="280" y2="300"/>
                <line class="tb-grid-line tb-grid-line--faint" x1="380" y1="0" x2="380" y2="300"/>
                <line class="tb-grid-line tb-grid-line--faint" x1="480" y1="0" x2="480" y2="300"/>
                <line class="tb-grid-line tb-grid-line--faint" x1="580" y1="0" x2="580" y2="300"/>
                <line class="tb-grid-line tb-grid-line--faint" x1="680" y1="0" x2="680" y2="300"/>
                <line class="tb-grid-line tb-grid-line--faint" x1="780" y1="0" x2="780" y2="300"/>
              </g>
              <!-- схема территории -->
              <path class="tb-land" d="M52 246 L150 214 L232 236 L300 196 L392 208 L470 152 L556 134 L640 158 L716 128 L770 160 L770 272 L52 272 Z"/>
              <!-- маршруты из Петербурга -->
              <path class="tb-route" d="M92 214 C150 200 230 186 300 178"/>
              <path class="tb-route tb-route--2" d="M92 214 C210 186 330 148 430 128"/>
              <path class="tb-route tb-route--3" d="M92 214 C280 200 470 152 626 132"/>
              <path class="tb-route tb-route--static" d="M92 214 C150 240 176 254 196 262"/>
              <path class="tb-route tb-route--static" d="M92 214 C300 214 520 186 700 168"/>
              <path class="tb-route tb-route--static" d="M92 214 C340 224 560 210 756 206"/>
              <!-- трасса поверх пунктира: ведётся точно через города (СПБ → Москва → Казань → Екатеринбург) -->
              <path class="tb-trace" d="M92 214 C180 190 232 182 300 178 C352 174 392 150 430 128 C466 109 496 100 526 98"/>
              <!-- бегущие импульсы по маршрутам -->
              <circle class="tb-run" cx="0" cy="0" r="2.8" style="--dx:208px;--dy:-36px"/>
              <circle class="tb-run tb-run--2" cx="0" cy="0" r="2.8" style="--dx:608px;--dy:-46px"/>
              <!-- города -->
              <circle class="tb-halo" cx="300" cy="178" r="6"/>
              <circle class="tb-city" cx="300" cy="178" r="3"/>
              <circle class="tb-halo" cx="430" cy="128" r="6"/>
              <circle class="tb-city" cx="430" cy="128" r="3"/>
              <circle class="tb-halo" cx="526" cy="98" r="6"/>
              <circle class="tb-city" cx="526" cy="98" r="3"/>
              <circle class="tb-halo" cx="626" cy="132" r="6"/>
              <circle class="tb-city" cx="626" cy="132" r="3"/>
              <circle class="tb-city" cx="700" cy="168" r="3"/>
              <circle class="tb-city" cx="756" cy="206" r="3"/>
              <circle class="tb-city" cx="196" cy="262" r="3"/>
              <circle class="tb-city" cx="152" cy="232" r="2.5"/>
              <!-- Петербург: пульсирующий хаб -->
              <circle class="tb-pulse" cx="92" cy="214" r="10"/>
              <circle class="tb-pulse tb-pulse--2" cx="92" cy="214" r="10"/>
              <circle class="tb-hub" cx="92" cy="214" r="5"/>
              <!-- подписи городов: полные названия -->
              <text class="tb-tag tb-tag--gold" x="24" y="198">САНКТ-ПЕТЕРБУРГ</text>
              <text class="tb-tag" x="62" y="248">ВОЛГОГРАД</text>
              <text class="tb-tag" x="214" y="264">КРАСНОДАР</text>
              <text class="tb-tag" x="266" y="160">МОСКВА</text>
              <text class="tb-tag" x="400" y="108">КАЗАНЬ</text>
              <text class="tb-tag" x="470" y="78">ЕКАТЕРИНБУРГ</text>
              <text class="tb-tag" x="560" y="112">НОВОСИБИРСК</text>
              <text class="tb-tag" x="662" y="150">ИРКУТСК</text>
              <text class="tb-tag" x="640" y="226">ВЛАДИВОСТОК</text>
              <!-- служебные строки -->
              <text class="tb-code" x="24" y="30">САМОВЫВОЗ И ПРИМЕРКА В ПИТЕРЕ</text>
              <text class="tb-code" x="560" y="30">ТРЕК 800 12 34 56</text>
              <text class="tb-tag tb-tag--gold" x="24" y="288">СДЭК · ПОЧТА РОССИИ · ЯНДЕКС</text>
              <text class="tb-code" x="612" y="288">ДОСТАВКА 2–5 ДНЕЙ</text>
              <!-- уголки рамки -->
              <path class="tb-corn" d="M14 40 L14 14 L40 14"/>
              <path class="tb-corn" d="M786 40 L786 14 L760 14"/>
              <path class="tb-corn" d="M14 260 L14 286 L40 286"/>
              <path class="tb-corn" d="M786 260 L786 286 L760 286"/>
              <!-- мигающие индикаторы -->
              <circle class="tb-dot" cx="470" cy="26" r="3"/>
              <circle class="tb-dot tb-dot--b" cx="486" cy="26" r="3"/>
              <circle class="tb-dot tb-dot--c" cx="502" cy="26" r="3"/>
            </svg>
          </div>
          <div class="tb-feat-txt">
            <i>03 / доставка</i>
            <u>Петербург и вся Россия</u>
            <b>В Петербурге можно забрать вещь самому и примерить перед покупкой. По России отправляем СДЭК и Почтой, трек-номер присылаем в день отправки. Упаковываем плотно и защищаем от влаги.</b>
          </div>
        </div>
        <div class="tb-feat">
          <div class="tb-feat-media tb-media-anim">
            <svg viewBox="0 0 800 300" preserveAspectRatio="xMidYMid meet" aria-hidden="true">
              <!-- недели: колонки, которые по очереди набирают вещи -->
              <g>
                <rect class="tb-week" x="44" y="66" width="90" height="164" rx="2"/>
                <rect class="tb-week tb-week--2" x="150" y="66" width="90" height="164" rx="2"/>
                <rect class="tb-week tb-week--3" x="256" y="66" width="90" height="164" rx="2"/>
                <rect class="tb-week tb-week--4" x="362" y="66" width="90" height="164" rx="2"/>
                <rect class="tb-week tb-week--5" x="468" y="66" width="90" height="164" rx="2"/>
                <rect class="tb-week tb-week--6" x="574" y="66" width="90" height="164" rx="2"/>
                <rect class="tb-week tb-week--7" x="680" y="66" width="90" height="164" rx="2"/>
              </g>
              <!-- вещи, всплывающие в неделях -->
              <g>
                <rect class="tb-chip" x="56" y="96" width="66" height="22" rx="2"/>
                <rect class="tb-chip" x="162" y="120" width="66" height="22" rx="2" style="animation-delay:.7s"/>
                <rect class="tb-chip" x="268" y="88" width="66" height="22" rx="2" style="animation-delay:1.05s"/>
                <rect class="tb-chip" x="374" y="142" width="66" height="22" rx="2" style="animation-delay:1.75s"/>
                <rect class="tb-chip" x="480" y="104" width="66" height="22" rx="2" style="animation-delay:2.1s"/>
                <rect class="tb-chip" x="586" y="158" width="66" height="22" rx="2" style="animation-delay:2.45s"/>
              </g>
              <!-- линия сканирования идёт вверх по сетке -->
              <line class="tb-scan" x1="30" y1="246" x2="770" y2="246"/>
              <line class="tb-grid-line" x1="30" y1="254" x2="770" y2="254"/>
              <text class="tb-tag tb-tag--dim" x="44" y="276">ПН</text>
              <text class="tb-tag tb-tag--dim" x="150" y="276">ВТ</text>
              <text class="tb-tag tb-tag--dim" x="256" y="276">СР</text>
              <text class="tb-tag tb-tag--dim" x="362" y="276">ЧТ</text>
              <text class="tb-tag tb-tag--dim" x="468" y="276">ПТ</text>
              <text class="tb-tag tb-tag--dim" x="574" y="276">СБ</text>
              <text class="tb-tag tb-tag--dim" x="680" y="276">ВС</text>
              <text class="tb-tag tb-tag--gold" x="44" y="46">НОВЫЙ ДРОП · ПЯТНИЦА 19:00</text>
              <text class="tb-code" x="640" y="46">+7 ВЕЩЕЙ</text>
              <text class="tb-code" x="44" y="296">АРХИВНЫЕ РЕЛИЗЫ · БРОНЬ В TELEGRAM</text>
            </svg>
          </div>
          <div class="tb-feat-txt">
            <i>04 / дропы</i>
            <u>Новые вещи каждую неделю</u>
            <b>Куртки, худи, свитшоты, карго и аксессуары Stone Island. Архивные релизы и редкие цвета выкладываем сначала в Telegram-группе, там же можно забронировать вещь.</b>
          </div>
        </div>
        <div class="tb-feat">
          <div class="tb-feat-media tb-media-sonya"><i></i><video class="tb-media-v" autoplay muted loop playsinline preload="auto" poster="/static/img/sonya-1200.avif?v=3"><source src="/static/img/sonya-anim.webm?v=1" type="video/webm"><source src="/static/img/sonya-anim.mp4?v=1" type="video/mp4"></video></div>
          <div class="tb-feat-txt">
            <i>05 / помощник</i>
            <u>ИИ-менеджер Соня в Telegram</u>
            <b>Отвечает круглосуточно. Подберёт модель и размер, покажет, что есть в наличии, поможет с оплатой и доставкой прямо в Telegram.</b>
            <a class="tb-feat-cta" href="https://t.me/torostore_bot" target="_blank" rel="noopener"><span>Попробовать</span><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="square" aria-hidden="true"><path d="M21 3L10.5 13.5M21 3l-7 18-3.5-7.5L3 10l18-7z"/></svg></a>
          </div>
        </div>
        <div class="tb-feat">
          <div class="tb-feat-media tb-media-anim">
            <svg viewBox="0 0 800 300" preserveAspectRatio="xMidYMid meet" aria-hidden="true">
              <rect class="tb-shot-frame" x="212" y="42" width="376" height="216"/>
              <line class="tb-shot-corner tb-shot-corner--tl" x1="212" y1="86" x2="212" y2="42"/>
              <line class="tb-shot-corner tb-shot-corner--tr" x1="588" y1="86" x2="588" y2="42"/>
              <circle class="tb-shot-lens" cx="400" cy="150" r="44"/>
              <circle class="tb-shot-lens-in" cx="400" cy="150" r="24"/>
              <line class="tb-shot-scan" x1="212" y1="150" x2="588" y2="150"/>
              <path class="tb-shot-badge" d="M340 152 l34 26 l86 -64"/>
            </svg>
          </div>
          <div class="tb-feat-txt">
            <i>06 / фото</i>
            <u>Фотографируем каждую вещь сами</u>
            <b>Не берём стоки и чужие снимки. Фотографируем конкретную вещь крупно, при разном свете, с бирками и всеми нюансами. Если нужен другой ракурс, снимем и пришлём.</b>
          </div>
        </div>
        <div class="tb-feat">
          <div class="tb-feat-media tb-media-anim">
            <svg viewBox="0 0 800 300" preserveAspectRatio="xMidYMid meet" aria-hidden="true">
              <rect class="tb-art-card" x="182" y="72" width="436" height="156"/>
              <rect class="tb-art-row tb-art-row--1" x="212" y="104" width="230" height="6"/>
              <rect class="tb-art-row tb-art-row--2" x="212" y="130" width="310" height="6"/>
              <rect class="tb-art-row tb-art-row--3" x="212" y="156" width="170" height="6"/>
              <g class="tb-art-code">
                <line x1="226" y1="192" x2="226" y2="214"/>
                <line x1="238" y1="192" x2="238" y2="214"/>
                <line x1="252" y1="192" x2="252" y2="214"/>
                <line x1="262" y1="192" x2="262" y2="214"/>
                <line x1="276" y1="192" x2="276" y2="214"/>
                <line x1="288" y1="192" x2="288" y2="214"/>
                <line x1="302" y1="192" x2="302" y2="214"/>
                <line x1="314" y1="192" x2="314" y2="214"/>
              </g>
              <circle class="tb-art-stamp" cx="548" cy="118" r="30"/>
              <path class="tb-art-stamp-mark" d="M536 118 l9 10 l18 -22"/>
            </svg>
          </div>
          <div class="tb-feat-txt">
            <i>07 / архив</i>
            <u>Подскажем модель, год и коллекцию</u>
            <b>Назовём модель, год и коллекцию, покажем артикул с бирки и объясним, чем эта версия отличается от современных, чтобы вы понимали, что покупаете.</b>
          </div>
        </div>
      </div>
    </div>
    </div>
    <div class="tb-rail"><s class="on"></s><s></s><s></s><s></s><s></s><s></s><s></s></div>
  </div>
</div>
</div>
<script src="/static/scene/bull-scene.js?v=36" defer></script>


<script>
/* Фото «замеры» (664 КБ) грузим ТОЛЬКО когда сцена реально показана. На телефоне каталог
   скрывает сцену (@media max-width:900px → #tbPin display:none), но браузер всё равно
   скачивал картинку впустую. Теперь src подставляется, только если у блока есть размер. */
(function(){
  function tbPhoto(){
    var im = document.querySelector('.tb-feat img[data-src]');
    if(!im) return;
    if(im.getBoundingClientRect().width < 2) return;      /* сцена скрыта — не качаем */
    var src = im.getAttribute('data-src');
    if(src){ im.setAttribute('src', src); im.removeAttribute('data-src'); }
  }
  window.addEventListener('load', function(){ setTimeout(tbPhoto, 250); });
  window.addEventListener('resize', tbPhoto);
  setTimeout(tbPhoto, 1000);
  setTimeout(tbPhoto, 2600);
})();
</script>
<!-- ===== /TORO BULL STAGE ===== -->
