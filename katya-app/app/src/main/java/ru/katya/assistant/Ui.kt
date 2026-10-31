package ru.katya.assistant

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties

// ---------- палитра ----------
private val Cream = Color(0xFFFBF5EE)
private val Sand = Color(0xFFF1E3D3)
private val Ink = Color(0xFF2B211C)
private val Muted = Color(0xFF7D6B60)
private val Terracotta = Color(0xFFC4623A)
private val Leaf = Color(0xFF4E8C6E)
private val Card = Color(0xFFFFFFFF)

@Composable
fun KatyaTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = lightColorScheme(
            primary = Terracotta, onPrimary = Color.White,
            secondary = Leaf, background = Cream, surface = Card, onSurface = Ink, onBackground = Ink,
        ),
        content = content,
    )
}

@Composable
fun KatyaScreen(vm: KatyaViewModel, onMic: () -> Unit) {
    val snack = remember { SnackbarHostState() }
    LaunchedEffect(vm.notice) {
        vm.notice?.let { snack.showSnackbar(it); vm.notice = null }
    }
    Box(
        Modifier
            .fillMaxSize()
            .background(Brush.verticalGradient(listOf(Cream, Sand)))
            .statusBarsPadding()
            .navigationBarsPadding()
            .imePadding()
    ) {
        BoxWithConstraints(Modifier.fillMaxSize()) {
            val boxH = maxHeight
            val wide = maxWidth > boxH && maxWidth > 700.dp
            if (wide) {
                Row(Modifier.fillMaxSize()) {
                    KatyaStage(vm, onMic, Modifier.weight(0.42f).fillMaxHeight())
                    Column(Modifier.weight(0.58f).fillMaxHeight().padding(end = 16.dp, top = 8.dp, bottom = 12.dp)) {
                        TopBar(vm)
                        ChatList(vm, Modifier.weight(1f))
                        QuickActions(vm)
                        InputBar(vm, onMic)
                    }
                }
            } else {
                Column(Modifier.fillMaxSize().padding(horizontal = 12.dp, vertical = 6.dp)) {
                    TopBar(vm)
                    KatyaStage(vm, onMic, Modifier.fillMaxWidth().height(boxH * 0.40f))
                    ChatList(vm, Modifier.weight(1f))
                    QuickActions(vm)
                    InputBar(vm, onMic)
                }
            }
        }

        if (vm.showMenu) MenuOverlay(vm)
        if (vm.showCart) CartDialog(vm)
        if (vm.showSettings) SettingsDialog(vm)

        SnackbarHost(snack, Modifier.align(Alignment.BottomCenter).padding(bottom = 90.dp))
    }
}

// ---------- Катя ----------

@Composable
private fun KatyaStage(vm: KatyaViewModel, onMic: () -> Unit, modifier: Modifier) {
    Box(modifier) {
        KatyaAvatar(
            mood = vm.mood,
            speaking = vm.speaking,
            micLevel = vm.micLevel,
            wordPulse = vm.wordPulse,
            happyPulse = vm.happyPulse,
            trayEmoji = vm.trayEmoji,
            voiceLevel = { vm.voiceLevel() },
            modifier = Modifier
                .fillMaxSize()
                .padding(top = 8.dp)
                .clickable(interactionSource = remember { MutableInteractionSource() }, indication = null) { onMic() },
        )
        // фото блюда, о котором говорит Катя: Нравится / Не нравится
        AnimatedVisibility(
            vm.showcase.isNotEmpty(),
            enter = fadeIn() + scaleIn(initialScale = 0.85f),
            exit = fadeOut() + scaleOut(targetScale = 0.9f),
            modifier = Modifier.align(Alignment.TopCenter).padding(top = 8.dp, start = 12.dp, end = 12.dp),
        ) {
            DishShowcase(vm)
        }
        // статус
        val status = when {
            vm.listening -> "🎙 Слушаю…"
            vm.speaking -> "💬 Говорю"
            vm.mood == Mood.THINKING -> "💭 Думаю…"
            vm.serverMode && !vm.serverConnected -> "⚠️ ${vm.serverStatus.ifBlank { "Нет связи с сервером" }}"
            else -> "👆 Нажмите на меня и спросите"
        }
        Column(
            Modifier.align(Alignment.BottomCenter).padding(bottom = 10.dp, start = 12.dp, end = 12.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            AnimatedVisibility(vm.listening && vm.partial.isNotBlank(), enter = fadeIn(), exit = fadeOut()) {
                Surface(shape = RoundedCornerShape(16.dp), color = Ink.copy(alpha = 0.85f)) {
                    Text(vm.partial, color = Color.White, fontSize = 18.sp, modifier = Modifier.padding(horizontal = 14.dp, vertical = 8.dp))
                }
            }
            Spacer(Modifier.height(6.dp))
            Surface(shape = RoundedCornerShape(50), color = Color.White.copy(alpha = 0.9f), shadowElevation = 2.dp) {
                Text(status, color = Ink, fontSize = 15.sp, modifier = Modifier.padding(horizontal = 14.dp, vertical = 6.dp))
            }
            if (vm.allergies.isNotEmpty()) {
                Spacer(Modifier.height(6.dp))
                Surface(shape = RoundedCornerShape(50), color = Color(0xFFFFE9E0)) {
                    Text("⚠️ Без: ${vm.allergies.joinToString(", ")}", color = Terracotta, fontSize = 13.sp,
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp))
                }
            }
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun TopBar(vm: KatyaViewModel) {
    var askPin by remember { mutableStateOf(false) }
    Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(
            Modifier.combinedClickable(onClick = {}, onLongClick = { askPin = true })
        ) {
            Text("Катя", fontSize = 26.sp, fontWeight = FontWeight.Bold, color = Ink)
            Text("ваша помощница · стол №${vm.settings.table}", fontSize = 13.sp, color = Muted)
        }
        Spacer(Modifier.weight(1f))
        if (vm.serverMode) {
            Surface(shape = RoundedCornerShape(50), color = if (vm.serverConnected) Color(0xFFE3F2EA) else Color(0xFFFFE9E0)) {
                Text(if (vm.serverConnected) "●" else "○", fontSize = 14.sp,
                    color = if (vm.serverConnected) Leaf else Terracotta, modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp))
            }
            Spacer(Modifier.width(8.dp))
        }
        CartButton(vm)
    }
    if (askPin) PinDialog(vm.settings.staffPin, onDismiss = { askPin = false }) { askPin = false; vm.showSettings = true }
}

@Composable
private fun CartButton(vm: KatyaViewModel) {
    run {
        val count = vm.cart.sumOf { it.qty }
        val total = vm.cart.sumOf { it.qty * it.dish.price }
        Button(
            onClick = { vm.showCart = true },
            colors = ButtonDefaults.buttonColors(containerColor = if (count > 0) Terracotta else Ink.copy(alpha = 0.08f),
                contentColor = if (count > 0) Color.White else Ink),
            shape = RoundedCornerShape(16.dp),
        ) {
            Text(if (count > 0) "🛒 $count · ${Fmt.price(total)}" else "🛒 Заказ", fontSize = 16.sp)
        }
    }
}

// ---------- чат ----------

@Composable
private fun ChatList(vm: KatyaViewModel, modifier: Modifier) {
    val state = rememberLazyListState()
    LaunchedEffect(vm.messages.size) {
        if (vm.messages.isNotEmpty()) state.animateScrollToItem(vm.messages.size - 1)
    }
    LazyColumn(modifier.fillMaxWidth(), state = state, contentPadding = PaddingValues(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        items(vm.messages, key = { it.id }) { m ->
            when {
                m.system -> SystemLine(m.text)
                m.fromKatya -> KatyaBubble(vm, m)
                else -> GuestBubble(m.text)
            }
        }
    }
}

@Composable
private fun KatyaBubble(vm: KatyaViewModel, m: ChatMsg) {
    Column(Modifier.fillMaxWidth()) {
        Row(verticalAlignment = Alignment.Top) {
            Box(Modifier.size(34.dp).clip(CircleShape).background(Color(0xFFFFE3D2)), contentAlignment = Alignment.Center) {
                Text("К", color = Terracotta, fontWeight = FontWeight.Bold)
            }
            Spacer(Modifier.width(8.dp))
            Surface(shape = RoundedCornerShape(topStart = 4.dp, topEnd = 18.dp, bottomEnd = 18.dp, bottomStart = 18.dp), color = Card, shadowElevation = 1.dp) {
                Text(m.text, color = Ink, fontSize = 17.sp, lineHeight = 23.sp, modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp).widthIn(max = 560.dp))
            }
        }
        if (m.dishIds.isNotEmpty()) {
            LazyRow(Modifier.padding(start = 42.dp, top = 8.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                items(m.dishIds) { id -> vm.menu.byId[id]?.let { DishCard(it, vm) } }
            }
        }
    }
}

@Composable
private fun DishShowcase(vm: KatyaViewModel) {
    val d = vm.showcase.getOrNull(vm.showIndex) ?: return
    val ctx = LocalContext.current
    val img = remember(d.photo) { Photos.load(ctx, d.photo) }
    val credit = remember(d.photo) { Photos.credit(ctx, d.photo) }
    BoxWithConstraints(Modifier.widthIn(max = 360.dp).fillMaxWidth()) {
        val imgH = minOf(maxWidth * 0.72f, 260.dp)
        Surface(shape = RoundedCornerShape(22.dp), color = Card, shadowElevation = 10.dp) {
            Column(Modifier.padding(10.dp)) {
                Box {
                    val shape = RoundedCornerShape(16.dp)
                    if (img != null) {
                        Image(img, contentDescription = d.name, contentScale = ContentScale.Crop,
                            modifier = Modifier.fillMaxWidth().height(imgH).clip(shape))
                    } else {
                        Box(Modifier.fillMaxWidth().height(imgH).clip(shape).background(Sand), contentAlignment = Alignment.Center) {
                            Text("🍽️", fontSize = 64.sp)
                        }
                    }
                    if (vm.showcase.size > 1) {
                        Surface(shape = RoundedCornerShape(50), color = Color.Black.copy(alpha = 0.5f),
                            modifier = Modifier.align(Alignment.TopStart).padding(8.dp)) {
                            Text("${vm.showIndex + 1} из ${vm.showcase.size}", color = Color.White, fontSize = 13.sp,
                                modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp))
                        }
                    }
                    Box(
                        Modifier.align(Alignment.TopEnd).padding(8.dp).size(34.dp).clip(CircleShape)
                            .background(Color.Black.copy(alpha = 0.5f)).clickable { vm.closeShowcase() },
                        contentAlignment = Alignment.Center,
                    ) { Text("✕", color = Color.White, fontSize = 16.sp) }
                }
                Spacer(Modifier.height(8.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(d.name, fontWeight = FontWeight.SemiBold, color = Ink, fontSize = 17.sp, maxLines = 2,
                        overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                    d.price?.takeIf { it > 0 }?.let {
                        Spacer(Modifier.width(8.dp))
                        Text(Fmt.price(it), fontWeight = FontWeight.Bold, color = Ink, fontSize = 16.sp)
                    }
                }
                if (credit.isNotBlank()) {
                    Text(credit, color = Muted, fontSize = 9.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                Spacer(Modifier.height(8.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = { vm.dislikeShown() }, modifier = Modifier.weight(1f).height(48.dp),
                        shape = RoundedCornerShape(14.dp)) {
                        Text("👎 Не нравится", fontSize = 15.sp, color = Ink)
                    }
                    Button(onClick = { vm.likeShown() }, modifier = Modifier.weight(1f).height(48.dp),
                        shape = RoundedCornerShape(14.dp), colors = ButtonDefaults.buttonColors(containerColor = Leaf)) {
                        Text("👍 Нравится", fontSize = 15.sp)
                    }
                }
            }
        }
    }
}

@Composable
private fun SystemLine(text: String) {
    Row(Modifier.fillMaxWidth().padding(start = 42.dp)) {
        Surface(shape = RoundedCornerShape(12.dp), color = Color(0xFFE3F2EA)) {
            Text(text, color = Leaf, fontSize = 14.sp, fontWeight = FontWeight.SemiBold,
                modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp))
        }
    }
}

@Composable
private fun GuestBubble(text: String) {
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
        Surface(shape = RoundedCornerShape(topStart = 18.dp, topEnd = 4.dp, bottomEnd = 18.dp, bottomStart = 18.dp), color = Ink) {
            Text(text, color = Color.White, fontSize = 17.sp, modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp).widthIn(max = 480.dp))
        }
    }
}

@Composable
private fun DishCard(d: Dish, vm: KatyaViewModel) {
    val inCart = vm.cart.firstOrNull { it.dish.id == d.id }?.qty ?: 0
    val risky = d.allergens.any { it in vm.allergies }
    Surface(shape = RoundedCornerShape(18.dp), color = Card, shadowElevation = 2.dp, modifier = Modifier.width(230.dp)) {
        Column(Modifier.padding(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(52.dp).clip(CircleShape).background(Sand), contentAlignment = Alignment.Center) {
                    Text(d.emoji, fontSize = 28.sp)
                }
                Spacer(Modifier.width(10.dp))
                Column {
                    Text(d.name, fontWeight = FontWeight.SemiBold, color = Ink, fontSize = 15.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    Text("${d.weight} · ${Fmt.price(d.price)}", color = Muted, fontSize = 13.sp)
                }
            }
            Spacer(Modifier.height(6.dp))
            Text(d.description, color = Ink.copy(alpha = 0.8f), fontSize = 13.sp, maxLines = 3, overflow = TextOverflow.Ellipsis)
            if (d.allergens.isNotEmpty()) {
                Text("Аллергены: ${d.allergens.joinToString(", ")}", color = if (risky) Terracotta else Muted, fontSize = 12.sp,
                    fontWeight = if (risky) FontWeight.Bold else FontWeight.Normal, modifier = Modifier.padding(top = 4.dp))
            }
            Spacer(Modifier.height(8.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedButton(onClick = { vm.askAbout(d.id) }, contentPadding = PaddingValues(horizontal = 10.dp), modifier = Modifier.height(38.dp)) {
                    Text("Подробнее", fontSize = 13.sp)
                }
                Button(onClick = { vm.quickAdd(d.id) }, contentPadding = PaddingValues(horizontal = 10.dp), modifier = Modifier.height(38.dp)) {
                    Text(if (inCart > 0) "+ Ещё ($inCart)" else "+ В заказ", fontSize = 13.sp)
                }
            }
        }
    }
}

// ---------- кнопки и ввод ----------

@Composable
private fun QuickActions(vm: KatyaViewModel) {
    Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(vertical = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Chip("📖 Меню") { vm.menuFromUi() }
        Chip("✨ Что посоветуешь?") { vm.recommendFromUi() }
        Chip("🙋 Позвать официанта") { vm.callWaiterFromUi() }
        Chip("🧾 Счёт") { vm.billFromUi() }
    }
}

@Composable
private fun Chip(text: String, onClick: () -> Unit) {
    Surface(
        shape = RoundedCornerShape(50), color = Color.White, shadowElevation = 1.dp,
        modifier = Modifier.clip(RoundedCornerShape(50)).clickable(onClick = onClick),
    ) {
        Text(text, color = Ink, fontSize = 15.sp, modifier = Modifier.padding(horizontal = 14.dp, vertical = 9.dp))
    }
}

@Composable
private fun InputBar(vm: KatyaViewModel, onMic: () -> Unit) {
    var text by remember { mutableStateOf("") }
    val send = { if (text.isNotBlank()) { vm.onUserText(text); text = "" } }
    Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        OutlinedTextField(
            value = text, onValueChange = { text = it },
            placeholder = { Text("Напишите Кате…") },
            singleLine = true,
            shape = RoundedCornerShape(24.dp),
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
            keyboardActions = KeyboardActions(onSend = { send() }),
            modifier = Modifier.weight(1f),
        )
        if (text.isNotBlank()) {
            Spacer(Modifier.width(8.dp))
            Button(onClick = { send() }, shape = CircleShape, modifier = Modifier.size(56.dp), contentPadding = PaddingValues(0.dp)) {
                Text("➤", fontSize = 22.sp)
            }
        }
        Spacer(Modifier.width(10.dp))
        MicButton(vm.listening, vm.micLevel, onMic)
    }
}

@Composable
private fun MicButton(listening: Boolean, level: Float, onClick: () -> Unit) {
    val inf = rememberInfiniteTransition(label = "mic")
    val pulse by inf.animateFloat(1f, 1.12f, infiniteRepeatable(tween(700), RepeatMode.Reverse), label = "pulse")
    Box(
        Modifier
            .size(64.dp)
            .scale(if (listening) pulse + level * 0.15f else 1f)
            .clip(CircleShape)
            .background(if (listening) Leaf else Terracotta)
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(if (listening) "■" else "🎤", fontSize = 26.sp, color = Color.White)
    }
}

// ---------- меню ----------

@Composable
private fun MenuOverlay(vm: KatyaViewModel) {
    var category by remember { mutableStateOf(vm.menu.categories.first()) }
    Dialog(onDismissRequest = { vm.showMenu = false }, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Surface(Modifier.fillMaxSize().padding(16.dp), shape = RoundedCornerShape(24.dp), color = Cream) {
            Column(Modifier.padding(16.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Меню", fontSize = 26.sp, fontWeight = FontWeight.Bold, color = Ink)
                    Spacer(Modifier.weight(1f))
                    TextButton(onClick = { vm.showMenu = false }) { Text("Закрыть ✕", fontSize = 16.sp) }
                }
                Row(Modifier.horizontalScroll(rememberScrollState()).padding(vertical = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    vm.menu.categories.forEach { c ->
                        val sel = c == category
                        Surface(
                            shape = RoundedCornerShape(50), color = if (sel) Ink else Color.White,
                            modifier = Modifier.clip(RoundedCornerShape(50)).clickable { category = c },
                        ) {
                            Text(c, color = if (sel) Color.White else Ink, fontSize = 15.sp, modifier = Modifier.padding(horizontal = 14.dp, vertical = 8.dp))
                        }
                    }
                }
                LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    items(vm.menu.dishes.filter { it.category == category }, key = { it.id }) { d -> MenuRow(d, vm) }
                }
            }
        }
    }
}

@Composable
private fun MenuRow(d: Dish, vm: KatyaViewModel) {
    val risky = d.allergens.any { it in vm.allergies }
    val inCart = vm.cart.firstOrNull { it.dish.id == d.id }?.qty ?: 0
    Surface(shape = RoundedCornerShape(18.dp), color = Card) {
        Row(Modifier.fillMaxWidth().padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(56.dp).clip(CircleShape).background(Sand), contentAlignment = Alignment.Center) { Text(d.emoji, fontSize = 30.sp) }
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f).clickable { vm.askAbout(d.id) }) {
                Text(d.name, fontWeight = FontWeight.SemiBold, fontSize = 17.sp, color = Ink)
                Text(d.description, fontSize = 14.sp, color = Ink.copy(alpha = 0.75f), maxLines = 2, overflow = TextOverflow.Ellipsis)
                Text(
                    "${d.weight}" + if (d.allergens.isNotEmpty()) " · аллергены: ${d.allergens.joinToString(", ")}" else "",
                    fontSize = 12.sp, color = if (risky) Terracotta else Muted,
                )
            }
            Spacer(Modifier.width(8.dp))
            Column(horizontalAlignment = Alignment.End) {
                Text(Fmt.price(d.price), fontWeight = FontWeight.Bold, fontSize = 16.sp, color = Ink)
                Spacer(Modifier.height(4.dp))
                Button(onClick = { vm.quickAdd(d.id) }, contentPadding = PaddingValues(horizontal = 12.dp), modifier = Modifier.height(38.dp)) {
                    Text(if (inCart > 0) "+ ($inCart)" else "+", fontSize = 16.sp)
                }
            }
        }
    }
}

// ---------- заказ ----------

@Composable
private fun CartDialog(vm: KatyaViewModel) {
    Dialog(onDismissRequest = { vm.showCart = false }) {
        Surface(shape = RoundedCornerShape(24.dp), color = Cream) {
            Column(Modifier.padding(20.dp).heightIn(max = 620.dp)) {
                Text("Ваш заказ", fontSize = 24.sp, fontWeight = FontWeight.Bold, color = Ink)
                Text("Это предварительный заказ: официант подойдёт и подтвердит его.", fontSize = 13.sp, color = Muted)
                Spacer(Modifier.height(10.dp))
                Column(Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState())) {
                    if (vm.cart.isEmpty()) Text("Пока пусто — спросите Катю, что попробовать!", color = Muted, modifier = Modifier.padding(vertical = 12.dp))
                    vm.cart.forEach { c ->
                        Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                            Text(c.dish.emoji, fontSize = 22.sp)
                            Spacer(Modifier.width(8.dp))
                            Column(Modifier.weight(1f)) {
                                Text(c.dish.name, color = Ink, fontSize = 16.sp)
                                Text(Fmt.price(c.dish.price * c.qty), color = Muted, fontSize = 13.sp)
                            }
                            QtyButton("−") { vm.changeQty(c.dish.id, -1) }
                            Text("${c.qty}", fontSize = 18.sp, modifier = Modifier.width(32.dp), textAlign = TextAlign.Center)
                            QtyButton("+") { vm.changeQty(c.dish.id, +1) }
                        }
                    }
                    if (vm.requests.isNotEmpty()) {
                        HorizontalDivider(Modifier.padding(vertical = 10.dp))
                        Text("Заявки официанту", fontWeight = FontWeight.SemiBold, color = Ink)
                        vm.requests.take(8).forEach { r ->
                            val mark = when (r.delivered) { true -> "✅"; false -> "⚠️"; null -> "🕒" }
                            Text("$mark ${r.timeText()} — ${r.title}", fontSize = 13.sp, color = Muted, modifier = Modifier.padding(vertical = 2.dp))
                        }
                    }
                }
                Spacer(Modifier.height(12.dp))
                val total = vm.cart.sumOf { it.qty * it.dish.price }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Итого: ${Fmt.price(total)}", fontSize = 20.sp, fontWeight = FontWeight.Bold, color = Ink)
                    Spacer(Modifier.weight(1f))
                    TextButton(onClick = { vm.showCart = false }) { Text("Закрыть") }
                }
                Button(
                    onClick = { vm.sendCartFromUi() }, enabled = vm.cart.isNotEmpty(),
                    modifier = Modifier.fillMaxWidth().height(54.dp), shape = RoundedCornerShape(16.dp),
                ) { Text("Отправить официанту", fontSize = 17.sp) }
            }
        }
    }
}

@Composable
private fun QtyButton(label: String, onClick: () -> Unit) {
    Box(
        Modifier.size(36.dp).clip(CircleShape).border(1.dp, Muted.copy(alpha = 0.4f), CircleShape).clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) { Text(label, fontSize = 18.sp, color = Ink) }
}

// ---------- персонал ----------

@Composable
private fun PinDialog(pin: String, onDismiss: () -> Unit, onOk: () -> Unit) {
    var value by remember { mutableStateOf("") }
    var wrong by remember { mutableStateOf(false) }
    var show by remember { mutableStateOf(false) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Вход для персонала") },
        text = {
            Column {
                OutlinedTextField(
                    value = value, onValueChange = { value = it.take(8); wrong = false },
                    label = { Text(if (wrong) "Неверный PIN" else "PIN (по умолчанию 0000)") },
                    isError = wrong, singleLine = true,
                    visualTransformation = if (show) VisualTransformation.None else PasswordVisualTransformation(),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword),
                )
                ShowSecret("Показать PIN", show) { show = it }
            }
        },
        confirmButton = { TextButton(onClick = { if (value == pin) onOk() else wrong = true }) { Text("Войти") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Отмена") } },
    )
}

/** Галочка «Показать …» под полем пароля: чтобы не вводить вслепую. */
@Composable
private fun ShowSecret(label: String, show: Boolean, onChange: (Boolean) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.clickable { onChange(!show) }) {
        Checkbox(checked = show, onCheckedChange = onChange)
        Text(label, color = Ink, fontSize = 14.sp)
    }
}

@Composable
private fun SettingsDialog(vm: KatyaViewModel) {
    val s0 = vm.settings
    var table by remember { mutableStateOf(s0.table) }
    var voiceOn by remember { mutableStateOf(s0.voiceEnabled) }
    var autoListen by remember { mutableStateOf(s0.autoListen) }
    var rate by remember { mutableStateOf(s0.speechRate) }
    var serverUrl by remember { mutableStateOf(s0.serverUrl) }
    var deviceKey by remember { mutableStateOf(s0.deviceKey) }
    var showKey by remember { mutableStateOf(false) }
    var hook by remember { mutableStateOf(s0.webhookUrl) }
    var pin by remember { mutableStateOf(s0.staffPin) }
    val voices = remember { vm.availableVoices() }
    var voiceName by remember { mutableStateOf(vm.currentVoiceName()) }

    fun current() = AppSettings(table.ifBlank { "1" }, voiceOn, autoListen, rate, serverUrl, deviceKey, hook, pin)

    Dialog(onDismissRequest = { vm.showSettings = false }, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Surface(Modifier.fillMaxWidth(0.94f).padding(vertical = 24.dp), shape = RoundedCornerShape(24.dp), color = Cream) {
            Column(Modifier.padding(20.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text("Настройки (персонал)", fontSize = 22.sp, fontWeight = FontWeight.Bold, color = Ink)

                OutlinedTextField(table, { table = it.take(4) }, label = { Text("Номер стола") }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number), modifier = Modifier.fillMaxWidth())

                SettingSwitch("Катя говорит вслух", voiceOn) { voiceOn = it }
                SettingSwitch("Слушать ответ сразу после вопроса Кати", autoListen) { autoListen = it }
                Text("Скорость речи: ${"%.1f".format(rate)}", color = Ink)
                Slider(value = rate, onValueChange = { rate = it }, valueRange = 0.7f..1.4f)

                Text("Голос: ${voiceName ?: "по умолчанию"}", color = Ink, fontSize = 14.sp)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = {
                        if (voices.isNotEmpty()) {
                            val i = voices.indexOf(voiceName ?: "")
                            voiceName = voices[(i + 1) % voices.size]
                        }
                        vm.previewVoice(voiceName, rate)
                    }) { Text(if (voices.isEmpty()) "Прослушать" else "Следующий голос ▶") }
                    TextButton(onClick = { voiceName = null; vm.previewVoice(null, rate) }) { Text("Сбросить") }
                }

                HorizontalDivider()
                Text("Сервер Кати: распознавание и голос Яндекса, YandexGPT, меню ресторана, заявки в приложение официанта. " +
                    "Ключ Яндекса хранится только на сервере. Сюда — адрес сервера и ключ стола из кабинета " +
                    "(или пароль устройств). Без ключа Катя работает офлайн на демо-меню.", fontSize = 13.sp, color = Muted)
                OutlinedTextField(serverUrl, { serverUrl = it }, label = { Text("Адрес сервера") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(deviceKey, { deviceKey = it }, label = { Text("Ключ стола") }, singleLine = true,
                    visualTransformation = if (showKey) VisualTransformation.None else PasswordVisualTransformation(),
                    modifier = Modifier.fillMaxWidth())
                ShowSecret("Показать ключ", showKey) { showKey = it }
                Text(
                    if (vm.serverMode) (if (vm.serverConnected) "● Сервер на связи" else "○ ${vm.serverStatus.ifBlank { "Нет связи" }}") else "Сейчас: офлайн-демо",
                    fontSize = 13.sp, color = if (vm.serverMode && vm.serverConnected) Leaf else Terracotta,
                )

                HorizontalDivider()
                Text("Только для офлайн-демо: куда слать заявки (POST JSON). Пусто — заявки видны только на планшете.", fontSize = 13.sp, color = Muted)
                OutlinedTextField(hook, { hook = it }, label = { Text("Адрес для заявок, https://…") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(pin, { pin = it.take(8) }, label = { Text("PIN персонала") }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword), modifier = Modifier.fillMaxWidth())

                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                    OutlinedButton(onClick = { vm.saveSettings(current(), voiceName); vm.newGuests() }, modifier = Modifier.weight(1f)) {
                        Text("Новые гости", textAlign = TextAlign.Center)
                    }
                    Button(onClick = { vm.saveSettings(current(), voiceName); vm.showSettings = false }, modifier = Modifier.weight(1f)) {
                        Text("Сохранить")
                    }
                }
                TextButton(onClick = { vm.showSettings = false }, modifier = Modifier.align(Alignment.End)) { Text("Отмена") }
            }
        }
    }
}

@Composable
private fun SettingSwitch(label: String, value: Boolean, onChange: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(label, color = Ink, modifier = Modifier.weight(1f))
        Switch(checked = value, onCheckedChange = onChange)
    }
}
