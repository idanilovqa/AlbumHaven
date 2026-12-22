package org.albumhaven.shell

import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Socket

/**
 * CI, 0.12.201: a ReturnToAppTest case could not bind the debug build's port, still held after the
 * previous case's origin closed. Each test owns the port from its origin's start until its close
 * returns; the next one binds it at once, with no retry.
 */
@ShellJob
@RunWith(AndroidJUnit4::class)
class DeviceOriginTest {
    @Test
    fun theDebugPortIsFreeTheMomentItsOriginClosesEvenWithAConnectionOpen() {
        repeat(60) { round ->
            val origin = DeviceOrigin { DeviceOrigin.html("ok") }.start(DeviceOrigin.DEV_PORT)
            val client = Socket()
            try {
                when (round % 3) {
                    // A request still arriving when the origin closes, as a page left loading.
                    1 -> connect(client).getOutputStream().write("GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n".toByteArray())
                    // A request answered on a connection kept open, as a page's keep-alive.
                    2 -> {
                        connect(client).getOutputStream().write("GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".toByteArray())
                        val status = client.getInputStream().bufferedReader().readLine()
                        assertTrue("Round $round: $status", status.orEmpty().startsWith("HTTP/1.1 200"))
                    }
                }
            } finally {
                origin.close()
            }
            client.close()
        }
    }

    @Test
    fun aSecondOriginOnTheDebugPortFailsNamingTheOneThatHoldsIt() {
        DeviceOrigin().start(DeviceOrigin.DEV_PORT).use {
            val failure = runCatching { DeviceOrigin().start(DeviceOrigin.DEV_PORT) }.exceptionOrNull()
            assertTrue("$failure", failure is IOException && failure.message.orEmpty().contains("TcpRelay started by"))
        }
        // The failed start left nothing holding the port.
        DeviceOrigin().start(DeviceOrigin.DEV_PORT).close()
    }

    private fun connect(client: Socket) = client.apply { connect(InetSocketAddress("127.0.0.1", DeviceOrigin.DEV_PORT), 2_000) }
}
