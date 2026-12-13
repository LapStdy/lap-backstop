// 生成物，勿手改：python scripts/gen_tokens.py 重算覆盖本文件。
// 源文件：docs/frontend/tokens/brand.tokens.json
// 源内容 sha256：46fa86cf2d27173655588ae0ebf0feaa5bb9bfc992c1e858e2d7fba2f7be8744

package lapbackstop.tokens

import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

object TokensColor {
    val amber: Color = Color(0xFFFFEA00)
    val carbon: Color = Color(0xFF1A1A1A)
    val dataBlue: Color = Color(0xFF0A8CC2)
    val errorRed: Color = Color(0xFFA62E08)
    val graphite: Color = Color(0xFF2B2D31)
    val lime: Color = Color(0xFFC6E84F)
    val nearBlack: Color = Color(0xFF121316)
    val panelDark: Color = Color(0xFF1E2024)
    val paperLight: Color = Color(0xFFF5F6F8)
    val runOrange: Color = Color(0xFFF08C00)
    val white: Color = Color(0xFFFFFFFF)
    val accent: Color = Color(0xFFFFEA00)
    val busy: Color = Color(0xFFF08C00)
    val busyInk: Color = Color(0xFF2A1600)
    val cancelled: Color = Color(0xFF6E7069)
    val cancelledInk: Color = Color(0xFFF5F6F8)
    val degraded: Color = Color(0xFFC79A00)
    val degradedInk: Color = Color(0xFF1A1A1A)
    val failed: Color = Color(0xFFA62E08)
    val failedInk: Color = Color(0xFFFFFFFF)
    val idle: Color = Color(0xFF6E7069)
    val idleInk: Color = Color(0xFFF5F6F8)
    val info: Color = Color(0xFF0A8CC2)
    val infoInk: Color = Color(0xFFFFFFFF)
    val ready: Color = Color(0xFFFFEA00)
    val readyInk: Color = Color(0xFF1A1A1A)
}

object TokensDark {
    val accentInk: Color = Color(0xFF121316)
    val focus: Color = Color(0xFFE9F5A8)
    val ink: Color = Color(0xFFF2F2EE)
    val inkSecondary: Color = Color(0xFFB7B8B0)
    val link: Color = Color(0xFF37B6F0)
    val muted: Color = Color(0xFF96978F)
    val paper: Color = Color(0xFF121316)
    val rule: Color = Color(0x24F2F2EE)
    val surface: Color = Color(0xFF1E2024)
    val surfaceSunken: Color = Color(0xFF191B1E)
    val contourStroke: Color = Color(0xFFF2F2EE)
    val filmBorder: Color = Color(0x29F2F2EE)
    val filmFill: Color = Color(0x12F2F2EE)
}

object TokensLayout {
    val container: Dp = 1440.dp
    val gutterDesktop: Dp = 64.dp
    val gutterPhone: Dp = 16.dp
    val gutterTablet: Dp = 24.dp
    val phoneStage: Dp = 420.dp
}

object TokensLight {
    val accentInk: Color = Color(0xFF1A1A1A)
    val focus: Color = Color(0xFF1A1A1A)
    val ink: Color = Color(0xFF1A1A1A)
    val inkSecondary: Color = Color(0xFF5C5E57)
    val link: Color = Color(0xFF0A8CC2)
    val muted: Color = Color(0xFF6A6C64)
    val paper: Color = Color(0xFFF5F6F8)
    val rule: Color = Color(0x1A1A1A1A)
    val surface: Color = Color(0xFFFFFFFF)
    val surfaceSunken: Color = Color(0xFFECEEF1)
    val contourStroke: Color = Color(0xFF1A1A1A)
    val filmBorder: Color = Color(0xD9FFFFFF)
    val filmFill: Color = Color(0xB8FFFFFF)
}

object TokensMotion {
    val easingIn: CubicBezierEasing = CubicBezierEasing(0.7f, 0f, 0.84f, 0f)
    val easingInOut: CubicBezierEasing = CubicBezierEasing(0.65f, 0f, 0.35f, 1f)
    val easingOut: CubicBezierEasing = CubicBezierEasing(0.16f, 1f, 0.3f, 1f)
    val longMs: Int = 420
    val microMs: Int = 120
    val shortMs: Int = 220
}

object TokensShape {
    val cut: Dp = 16.dp
    val cutSmall: Dp = 10.dp
    val radiusCard: Dp = 12.dp
    val radiusItem: Dp = 8.dp
    val radiusNone: Dp = 0.dp
    val radiusPill: Dp = 999.dp
}

object TokensSpacing {
    val space2xl: Dp = 64.dp
    val space2xs: Dp = 4.dp
    val space3xl: Dp = 96.dp
    val space3xs: Dp = 2.dp
    val space4xl: Dp = 144.dp
    val spaceLg: Dp = 24.dp
    val spaceMd: Dp = 16.dp
    val spaceSm: Dp = 12.dp
    val spaceXl: Dp = 40.dp
    val spaceXs: Dp = 8.dp
}

object TokensSurface {
    val contourIndexEvery: Int = 5
    val contourLineWidth: Dp = 1.dp
    val contourOpacityFaint: Float = 0.13f
    val contourOpacityFull: Float = 0.2f
    val contourOpacityNone: Float = 0f
    val filmBlur: Dp = 12.dp
}

object TokensTypography {
    val size2xl: TextUnit = 27.648.sp
    val size3xl: TextUnit = 33.184.sp
    val sizeLg: TextUnit = 19.2.sp
    val sizeMd: TextUnit = 16.sp
    val sizeSm: TextUnit = 14.sp
    val sizeXl: TextUnit = 23.04.sp
    val sizeXs: TextUnit = 12.sp
}
