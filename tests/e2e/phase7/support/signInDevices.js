import { createHmac } from 'node:crypto';

const BASE32 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';

/** An authenticator app (RFC 6238: SHA-1, 30 seconds) that holds the key the set-up dialog shows. */
export class AuthenticatorApp {
  constructor(shownKey) {
    const bits = [...shownKey.replaceAll(' ', '')].map((mark) => BASE32.indexOf(mark).toString(2).padStart(5, '0')).join('');
    this.key = Buffer.from(bits.match(/.{8}/g).map((byte) => Number.parseInt(byte, 2)));
  }

  code() {
    const step = Buffer.alloc(8);
    step.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000)));
    const digest = createHmac('sha1', this.key).update(step).digest();
    const offset = digest.at(-1) & 0x0f;
    return String((digest.readUInt32BE(offset) & 0x7fffffff) % 1_000_000).padStart(6, '0');
  }

  /** A code the app does not show now, nor just before or after. */
  wrongCode() {
    return String((Number(this.code()) + 123_457) % 1_000_000).padStart(6, '0');
  }
}

/** A device with a fingerprint reader, as Chrome's own virtual authenticator, for one page. */
export class PasskeyDevice {
  static async on(page) {
    const session = await page.context().newCDPSession(page);
    await session.send('WebAuthn.enable');
    const { authenticatorId } = await session.send('WebAuthn.addVirtualAuthenticator', { options: {
      protocol: 'ctap2', transport: 'internal', hasResidentKey: true, hasUserVerification: true, isUserVerified: true,
      automaticPresenceSimulation: true,
    } });
    return new PasskeyDevice(session, authenticatorId);
  }

  constructor(session, authenticatorId) {
    this.session = session;
    this.authenticatorId = authenticatorId;
  }

  /** From now on the device recognizes its owner, or refuses the person in front of it. */
  async recognizes(recognized) {
    await this.session.send('WebAuthn.setUserVerified', { authenticatorId: this.authenticatorId, isUserVerified: recognized });
  }

  async passkeys() {
    return (await this.session.send('WebAuthn.getCredentials', { authenticatorId: this.authenticatorId })).credentials;
  }

  /** As a password manager that carries passkeys to another device. */
  async copyPasskeysTo(device) {
    for (const credential of await this.passkeys()) {
      await device.session.send('WebAuthn.addCredential', { authenticatorId: device.authenticatorId, credential });
    }
  }
}
